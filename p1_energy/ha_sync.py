"""Read-only Home Assistant SQLite P1 meter importer with multi-integration auto-discovery."""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from p1_energy.db import db_session, set_meta

# Auto-discovery candidates across popular Dutch Home Assistant P1 integrations:
# SlimmeLezer (ESPHome), HA DSMR, and HomeWizard Energy P1.
STAT_CANDIDATES: dict[str, tuple[str, ...]] = {
    "elec_t1_kwh": (
        "sensor.slimmelezer_energy_consumed_tariff_1",
        "sensor.electricity_meter_energy_consumption_tarif_1",
        "sensor.energy_consumption_tarif_1",
        "sensor.p1_meter_energy_import_t1",
        "sensor.p1_meter_total_power_import_t1",
    ),
    "elec_t2_kwh": (
        "sensor.slimmelezer_energy_consumed_tariff_2",
        "sensor.electricity_meter_energy_consumption_tarif_2",
        "sensor.energy_consumption_tarif_2",
        "sensor.p1_meter_energy_import_t2",
        "sensor.p1_meter_total_power_import_t2",
    ),
    "elec_prod_t1_kwh": (
        "sensor.slimmelezer_energy_produced_tariff_1",
        "sensor.electricity_meter_energy_production_tarif_1",
        "sensor.energy_production_tarif_1",
        "sensor.p1_meter_energy_export_t1",
        "sensor.p1_meter_total_power_export_t1",
    ),
    "elec_prod_t2_kwh": (
        "sensor.slimmelezer_energy_produced_tariff_2",
        "sensor.electricity_meter_energy_production_tarif_2",
        "sensor.energy_production_tarif_2",
        "sensor.p1_meter_energy_export_t2",
        "sensor.p1_meter_total_power_export_t2",
    ),
    "gas_m3": (
        "sensor.slimmelezer_gas_consumed",
        "sensor.gas_meter_gas_consumption",
        "sensor.gas_consumption",
        "sensor.p1_meter_total_gas",
    ),
}

POWER_CANDIDATES: dict[str, tuple[str, ...]] = {
    "power_consumed": (
        "sensor.slimmelezer_power_consumed",
        "sensor.electricity_meter_power_consumption",
        "sensor.power_consumption",
        "sensor.p1_meter_active_power",
    ),
    "power_produced": (
        "sensor.slimmelezer_power_produced",
        "sensor.electricity_meter_power_production",
        "sensor.power_production",
    ),
}

ENV_ENTITY_OVERRIDES: dict[str, str] = {
    "elec_t1_kwh": "P1_ELEC_T1_ENTITY",
    "elec_t2_kwh": "P1_ELEC_T2_ENTITY",
    "elec_prod_t1_kwh": "P1_ELEC_PROD_T1_ENTITY",
    "elec_prod_t2_kwh": "P1_ELEC_PROD_T2_ENTITY",
    "gas_m3": "P1_GAS_ENTITY",
    "power_consumed": "P1_POWER_CONSUMED_ENTITY",
    "power_produced": "P1_POWER_PRODUCED_ENTITY",
}

MAX_REASONABLE_DELTA = 100.0
MAX_GAP_HOURS = 48


def parse_subdevices(raw: str | None = None) -> list[tuple[str, str]]:
    """Parse `Name:sensor.entity_id,Name2:sensor.entity_id2` into `(label, entity_id)` tuples."""
    source = raw if raw is not None else os.environ.get("P1_SUBDEVICES", "")
    devices: list[tuple[str, str]] = []
    for entry in source.split(","):
        item = entry.strip()
        if not item or ":" not in item:
            continue
        label, entity_id = item.split(":", 1)
        label = label.strip()
        entity_id = entity_id.strip()
        if label and entity_id:
            devices.append((label, entity_id))
    return devices


def _open_ha_ro(ha_db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{ha_db_path}?mode=ro", uri=True, timeout=10.0)
    conn.execute("PRAGMA query_only = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def _resolve_stat_meta(
    ha_conn: sqlite3.Connection, key: str, candidates: tuple[str, ...]
) -> tuple[int, str, str | None] | None:
    override = os.environ.get(ENV_ENTITY_OVERRIDES.get(key, ""), "").strip()
    ordered = ((override,) + candidates) if override else candidates
    for stat_id in ordered:
        row = ha_conn.execute(
            "SELECT id, statistic_id, unit_of_measurement "
            "FROM statistics_meta WHERE statistic_id = ?",
            (stat_id,),
        ).fetchone()
        if row:
            return int(row[0]), str(row[1]), str(row[2]) if row[2] is not None else None
    return None


def _resolve_state_meta(
    ha_conn: sqlite3.Connection, key: str, candidates: tuple[str, ...]
) -> tuple[int, str] | None:
    override = os.environ.get(ENV_ENTITY_OVERRIDES.get(key, ""), "").strip()
    ordered = ((override,) + candidates) if override else candidates
    for entity_id in ordered:
        row = ha_conn.execute(
            "SELECT metadata_id, entity_id FROM states_meta WHERE entity_id = ?",
            (entity_id,),
        ).fetchone()
        if row:
            return int(row[0]), str(row[1])
    return None


def _compute_deltas(rows: list[tuple[int, float]]) -> dict[int, float]:
    """Convert cumulative hourly (start_ts, sum) series into per-hour deltas."""
    deltas: dict[int, float] = {}
    if len(rows) < 2:
        return deltas

    prev_ts, prev_sum = rows[0]
    for raw_ts, raw_sum in rows[1:]:
        ts = (int(raw_ts) // 3600) * 3600
        if raw_sum is None or prev_sum is None:
            prev_ts = ts
            if raw_sum is not None:
                prev_sum = float(raw_sum)
            continue
        cur_sum = float(raw_sum)
        delta = cur_sum - prev_sum
        gap_hours = (ts - prev_ts) // 3600

        if gap_hours <= 0:
            prev_ts = ts
            prev_sum = cur_sum
            continue

        if delta < 0.0 or delta > MAX_REASONABLE_DELTA * min(gap_hours, MAX_GAP_HOURS):
            delta = 0.0

        if gap_hours == 1:
            deltas[ts] = deltas.get(ts, 0.0) + delta
        elif 1 < gap_hours <= MAX_GAP_HOURS:
            per_hour = delta / gap_hours
            for step in range(1, gap_hours + 1):
                slot_ts = prev_ts + step * 3600
                deltas[slot_ts] = deltas.get(slot_ts, 0.0) + per_hour
        else:
            deltas[ts] = deltas.get(ts, 0.0) + 0.0

        prev_ts = ts
        prev_sum = cur_sum

    return deltas


def _extract_series(
    ha_conn: sqlite3.Connection, fetch_since_ts: int
) -> tuple[dict[int, dict[str, float]], dict[int, dict[str, float]], int]:
    closed_by_hour: dict[int, dict[str, float]] = {}
    partial_by_hour: dict[int, dict[str, float]] = {}
    max_closed_ts = 0

    for col, candidates in STAT_CANDIDATES.items():
        resolved = _resolve_stat_meta(ha_conn, col, candidates)
        if not resolved:
            continue
        meta_id, _stat_id, _unit = resolved

        raw_rows = ha_conn.execute(
            """
            SELECT start_ts, sum
            FROM statistics
            WHERE metadata_id = ? AND start_ts >= ? AND sum IS NOT NULL
            ORDER BY start_ts ASC
            """,
            (meta_id, fetch_since_ts),
        ).fetchall()
        series = [(int(r[0]), float(r[1])) for r in raw_rows]
        if not series:
            continue

        last_ts, last_sum = series[-1]
        last_h_ts = (last_ts // 3600) * 3600
        if last_h_ts > max_closed_ts:
            max_closed_ts = last_h_ts

        deltas = _compute_deltas(series)
        for hour_ts, val in deltas.items():
            closed_by_hour.setdefault(hour_ts, {})[col] = val

        st_rows = ha_conn.execute(
            """
            SELECT (CAST(start_ts AS INTEGER) / 3600) * 3600 AS h_ts, MAX(sum)
            FROM statistics_short_term
            WHERE metadata_id = ? AND start_ts >= ? AND sum IS NOT NULL
            GROUP BY h_ts
            ORDER BY h_ts ASC
            """,
            (meta_id, last_h_ts + 3600),
        ).fetchall()
        prev_sum = last_sum
        for h_ts, max_sum in st_rows:
            h_ts_i = int(h_ts)
            cur_sum = float(max_sum)
            p_delta = cur_sum - prev_sum
            if p_delta < 0.0 or p_delta > MAX_REASONABLE_DELTA:
                p_delta = 0.0
            partial_by_hour.setdefault(h_ts_i, {})[col] = p_delta
            prev_sum = cur_sum

    for h_ts in list(partial_by_hour.keys()):
        if h_ts in closed_by_hour:
            del partial_by_hour[h_ts]

    return closed_by_hour, partial_by_hour, max_closed_ts


def sync_from_home_assistant(ha_db_path: Path, app_db_path: Path) -> dict[str, Any]:
    """Import finalized hourly stats and current partial hour from HA SQLite read-only."""
    if not ha_db_path.exists():
        raise FileNotFoundError(f"Home Assistant database not found at {ha_db_path}")

    now = int(time.time())
    with db_session(app_db_path) as app_conn:
        row = app_conn.execute(
            "SELECT MAX(hour_ts) FROM hourly_usage WHERE is_partial = 0"
        ).fetchone()
        max_closed_prev = int(row[0]) if row and row[0] is not None else None

    fetch_since_ts = (max_closed_prev - 7200) if max_closed_prev is not None else 0

    ha_conn = _open_ha_ro(ha_db_path)
    try:
        closed_by_hour, partial_by_hour, _ = _extract_series(ha_conn, fetch_since_ts)
    finally:
        ha_conn.close()

    cols = list(STAT_CANDIDATES.keys())
    with db_session(app_db_path) as app_conn:
        if closed_by_hour:
            app_conn.executemany(
                """
                INSERT INTO hourly_usage (
                    hour_ts, elec_t1_kwh, elec_t2_kwh, elec_prod_t1_kwh,
                    elec_prod_t2_kwh, gas_m3, is_partial, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                ON CONFLICT(hour_ts) DO UPDATE SET
                    elec_t1_kwh = excluded.elec_t1_kwh,
                    elec_t2_kwh = excluded.elec_t2_kwh,
                    elec_prod_t1_kwh = excluded.elec_prod_t1_kwh,
                    elec_prod_t2_kwh = excluded.elec_prod_t2_kwh,
                    gas_m3 = excluded.gas_m3,
                    is_partial = 0,
                    updated_at = excluded.updated_at
                """,
                [
                    (h_ts, *(values.get(c, 0.0) for c in cols), now)
                    for h_ts, values in sorted(closed_by_hour.items())
                ],
            )
        if partial_by_hour:
            app_conn.executemany(
                """
                INSERT INTO hourly_usage (
                    hour_ts, elec_t1_kwh, elec_t2_kwh, elec_prod_t1_kwh,
                    elec_prod_t2_kwh, gas_m3, is_partial, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(hour_ts) DO UPDATE SET
                    elec_t1_kwh = excluded.elec_t1_kwh,
                    elec_t2_kwh = excluded.elec_t2_kwh,
                    elec_prod_t1_kwh = excluded.elec_prod_t1_kwh,
                    elec_prod_t2_kwh = excluded.elec_prod_t2_kwh,
                    gas_m3 = excluded.gas_m3,
                    is_partial = 1,
                    updated_at = excluded.updated_at
                WHERE hourly_usage.is_partial = 1
                """,
                [
                    (h_ts, *(values.get(c, 0.0) for c in cols), now)
                    for h_ts, values in sorted(partial_by_hour.items())
                ],
            )

        set_meta(app_conn, "last_ha_sync_ts", str(now))
        set_meta(app_conn, "last_ha_sync_error", "")
        summary = app_conn.execute(
            """
            SELECT
                COUNT(*) AS total_hours,
                SUM(CASE WHEN is_partial = 0 THEN 1 ELSE 0 END) AS closed_hours,
                MIN(hour_ts) AS min_hour_ts,
                MAX(hour_ts) AS max_hour_ts,
                COALESCE(SUM(elec_t1_kwh), 0.0) AS sum_t1,
                COALESCE(SUM(elec_t2_kwh), 0.0) AS sum_t2,
                COALESCE(SUM(gas_m3), 0.0) AS sum_gas
            FROM hourly_usage
            """
        ).fetchone()

    return {
        "closed_upserted": len(closed_by_hour),
        "partial_upserted": len(partial_by_hour),
        "total_hours": int(summary["total_hours"] or 0),
        "closed_hours": int(summary["closed_hours"] or 0),
        "min_hour_ts": summary["min_hour_ts"],
        "max_hour_ts": summary["max_hour_ts"],
        "sum_elec_t1_kwh": round(float(summary["sum_t1"]), 3),
        "sum_elec_t2_kwh": round(float(summary["sum_t2"]), 3),
        "sum_elec_total_kwh": round(float(summary["sum_t1"]) + float(summary["sum_t2"]), 3),
        "sum_gas_m3": round(float(summary["sum_gas"]), 3),
    }


def extract_ha_payload(
    ha_db_path: Path,
    ha_backups_dir: Path | None = None,
    since_closed_ts: int = 0,
) -> dict[str, Any]:
    """Read HA SQLite strictly read-only and build an outbound ingest payload."""
    if not ha_db_path.exists():
        raise FileNotFoundError(f"Home Assistant database not found at {ha_db_path}")

    from p1_energy.backups import inspect_ha_backups

    fetch_since_ts = max(0, since_closed_ts - 7200) if since_closed_ts > 0 else 0
    ha_conn = _open_ha_ro(ha_db_path)
    try:
        closed_by_hour, partial_by_hour, max_closed_ts = _extract_series(ha_conn, fetch_since_ts)
    finally:
        ha_conn.close()

    cols = list(STAT_CANDIDATES.keys())
    hours: list[dict[str, Any]] = []
    for h_ts in sorted(closed_by_hour.keys()):
        vals = closed_by_hour[h_ts]
        hours.append(
            {
                "hour_ts": h_ts,
                **{c: round(vals.get(c, 0.0), 6) for c in cols},
                "is_partial": 0,
            }
        )
    for h_ts in sorted(partial_by_hour.keys()):
        vals = partial_by_hour[h_ts]
        hours.append(
            {
                "hour_ts": h_ts,
                **{c: round(vals.get(c, 0.0), 6) for c in cols},
                "is_partial": 1,
            }
        )

    return {
        "hours": hours,
        "max_closed_hour_ts": max(max_closed_ts, since_closed_ts),
        "live": get_live_p1(ha_db_path),
        "ha_backups": inspect_ha_backups(ha_backups_dir) if ha_backups_dir else None,
    }


def _parse_float(raw: str | None) -> float | None:
    if raw is None or raw in ("unknown", "unavailable", ""):
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _power_to_watts(raw_val: float | None, unit: str | None) -> int | None:
    if raw_val is None:
        return None
    if unit and unit.strip().lower() == "w":
        return round(raw_val)
    return round(raw_val * 1000.0)


def get_live_p1(ha_db_path: Path) -> dict[str, Any]:
    """Read latest P1 states using the indexed (metadata_id, last_updated_ts) lookup."""
    result: dict[str, Any] = {
        "available": False,
        "power_consumed_w": None,
        "power_produced_w": None,
        "meter_t1_kwh": None,
        "meter_t2_kwh": None,
        "meter_gas_m3": None,
        "last_updated_ts": None,
        "devices": [],
    }
    if not ha_db_path.exists():
        return result

    ha_conn = _open_ha_ro(ha_db_path)
    try:
        latest_ts: float | None = None
        power_vals: dict[str, int | None] = {}

        for p_key, candidates in POWER_CANDIDATES.items():
            st_meta = _resolve_state_meta(ha_conn, p_key, candidates)
            if not st_meta:
                power_vals[p_key] = None
                continue
            meta_id, entity_id = st_meta
            unit_row = ha_conn.execute(
                "SELECT unit_of_measurement FROM statistics_meta WHERE statistic_id = ?",
                (entity_id,),
            ).fetchone()
            unit = str(unit_row[0]) if unit_row and unit_row[0] is not None else "kW"
            st_row = ha_conn.execute(
                """
                SELECT state, last_updated_ts
                FROM states
                WHERE metadata_id = ?
                ORDER BY last_updated_ts DESC
                LIMIT 1
                """,
                (meta_id,),
            ).fetchone()
            if st_row:
                power_vals[p_key] = _power_to_watts(_parse_float(st_row[0]), unit)
                if p_key == "power_consumed" and st_row[1] is not None:
                    latest_ts = float(st_row[1])
            else:
                power_vals[p_key] = None

        meter_vals: dict[str, float | None] = {}
        for key, stat_key in (
            ("meter_t1_kwh", "elec_t1_kwh"),
            ("meter_t2_kwh", "elec_t2_kwh"),
            ("meter_gas_m3", "gas_m3"),
        ):
            st_meta = _resolve_state_meta(ha_conn, stat_key, STAT_CANDIDATES[stat_key])
            if not st_meta:
                meter_vals[key] = None
                continue
            st_row = ha_conn.execute(
                """
                SELECT state
                FROM states
                WHERE metadata_id = ?
                ORDER BY last_updated_ts DESC
                LIMIT 1
                """,
                (st_meta[0],),
            ).fetchone()
            val = _parse_float(st_row[0]) if st_row else None
            meter_vals[key] = round(val, 3) if val is not None else None

        devices: list[dict[str, Any]] = []
        for label, entity_id in parse_subdevices():
            meta_row = ha_conn.execute(
                "SELECT metadata_id FROM states_meta WHERE entity_id = ?",
                (entity_id,),
            ).fetchone()
            power_w: float | None = None
            if meta_row:
                st_row = ha_conn.execute(
                    """
                    SELECT state
                    FROM states
                    WHERE metadata_id = ?
                    ORDER BY last_updated_ts DESC
                    LIMIT 1
                    """,
                    (meta_row[0],),
                ).fetchone()
                raw_w = _parse_float(st_row[0]) if st_row else None
                power_w = round(raw_w, 1) if raw_w is not None else None
            devices.append({"name": label, "power_w": power_w})

        result.update(
            {
                "available": (
                    power_vals.get("power_consumed") is not None
                    or meter_vals.get("meter_t1_kwh") is not None
                ),
                "power_consumed_w": power_vals.get("power_consumed"),
                "power_produced_w": power_vals.get("power_produced"),
                "meter_t1_kwh": meter_vals.get("meter_t1_kwh"),
                "meter_t2_kwh": meter_vals.get("meter_t2_kwh"),
                "meter_gas_m3": meter_vals.get("meter_gas_m3"),
                "last_updated_ts": int(latest_ts) if latest_ts is not None else None,
                "devices": devices,
            }
        )
    finally:
        ha_conn.close()

    return result
