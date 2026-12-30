"""Tests for HA read-only delta importer, gap distribution, and contract timeline."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from p1_energy.db import HybridRow, detect_active_overlaps, init_db, translate_qmark_sql
from p1_energy.ha_sync import extract_ha_payload, parse_subdevices, sync_from_home_assistant


def _build_synthetic_ha_db(path: Path) -> int:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE statistics_meta (
            id INTEGER PRIMARY KEY, statistic_id TEXT UNIQUE, unit_of_measurement TEXT
        );
        CREATE TABLE statistics (
            id INTEGER PRIMARY KEY, metadata_id INTEGER, start_ts REAL, sum REAL
        );
        CREATE TABLE statistics_short_term (
            id INTEGER PRIMARY KEY, metadata_id INTEGER, start_ts REAL, sum REAL
        );
        CREATE TABLE states_meta (metadata_id INTEGER PRIMARY KEY, entity_id TEXT UNIQUE);
        CREATE TABLE states (
            state_id INTEGER PRIMARY KEY, metadata_id INTEGER, state TEXT, last_updated_ts REAL
        );
        """
    )
    sensors = [
        (1, "sensor.p1_meter_energy_import_t1", "kWh"),
        (2, "sensor.p1_meter_energy_import_t2", "kWh"),
        (3, "sensor.p1_meter_total_gas", "m³"),
        (4, "sensor.p1_meter_active_power", "W"),
    ]
    conn.executemany("INSERT INTO statistics_meta VALUES (?, ?, ?)", sensors)
    t0 = 1775001600  # 2026-04-01 00:00:00 UTC
    # Tariff 1 has a 2-hour gap between t0+3600 and t0+10800 with +2.0 kWh total -> 1.0 kWh/hour.
    conn.executemany(
        "INSERT INTO statistics (metadata_id, start_ts, sum) VALUES (?, ?, ?)",
        [
            (1, t0, 100.0),
            (1, t0 + 3600, 101.0),
            (1, t0 + 10800, 103.0),
            (2, t0, 200.0),
            (2, t0 + 3600, 200.5),
            (2, t0 + 7200, 201.0),
            (2, t0 + 10800, 202.0),
            (3, t0, 50.0),
            (3, t0 + 3600, 50.2),
            (3, t0 + 7200, 50.4),
            (3, t0 + 10800, 50.7),
        ],
    )
    # In-progress short-term hour t0 + 14400
    conn.execute(
        "INSERT INTO statistics_short_term (metadata_id, start_ts, sum) VALUES (?, ?, ?)",
        (1, t0 + 14400 + 300, 103.4),
    )
    conn.executemany(
        "INSERT INTO states_meta VALUES (?, ?)",
        [
            (1, "sensor.p1_meter_active_power"),
            (2, "sensor.p1_meter_energy_import_t1"),
            (3, "sensor.office_plug_power"),
        ],
    )
    conn.executemany(
        "INSERT INTO states (metadata_id, state, last_updated_ts) VALUES (?, ?, ?)",
        [(1, "450", t0 + 14700), (2, "103.4", t0 + 14700), (3, "62.5", t0 + 14700)],
    )
    conn.commit()
    conn.close()
    return t0


def test_ha_sync_and_extract_payload(tmp_path: Path, monkeypatch) -> None:
    ha_db = tmp_path / "ha.db"
    app_db = tmp_path / "app.db"
    t0 = _build_synthetic_ha_db(ha_db)
    init_db(app_db)
    monkeypatch.setenv("P1_SUBDEVICES", "Office:sensor.office_plug_power")

    res = sync_from_home_assistant(ha_db, app_db)
    assert res["closed_hours"] == 3
    assert res["partial_upserted"] == 1
    assert abs(res["sum_elec_t1_kwh"] - 3.4) < 1e-4
    assert abs(res["sum_elec_t2_kwh"] - 2.0) < 1e-4
    assert abs(res["sum_gas_m3"] - 0.7) < 1e-4

    payload = extract_ha_payload(ha_db, since_closed_ts=0)
    assert len(payload["hours"]) == 4
    assert payload["live"]["power_consumed_w"] == 450
    assert payload["live"]["devices"] == [{"name": "Office", "power_w": 62.5}]
    by_h = {h["hour_ts"]: h for h in payload["hours"]}
    assert abs(by_h[t0 + 7200]["elec_t1_kwh"] - 1.0) < 1e-6
    assert abs(by_h[t0 + 10800]["elec_t1_kwh"] - 1.0) < 1e-6
    assert by_h[t0 + 14400]["is_partial"] == 1


def test_translate_qmark_hybrid_row_and_subdevices() -> None:
    sql = "SELECT * FROM t WHERE a = ? AND note = 'why?' AND b = ?"
    assert translate_qmark_sql(sql) == "SELECT * FROM t WHERE a = %s AND note = 'why?' AND b = %s"
    row = HybridRow(("id", "name"), (7, "demo"))
    assert row[0] == 7
    assert row["name"] == "demo"
    assert dict(row) == {"id": 7, "name": "demo"}
    assert parse_subdevices("Fridge:sensor.a, , Office:sensor.b,invalid") == [
        ("Fridge", "sensor.a"),
        ("Office", "sensor.b"),
    ]


def test_active_overlap_detection() -> None:
    warnings = detect_active_overlaps(
        [
            {"name": "A", "role": "active", "start_date": "2026-01-01", "end_date": "2026-06-30"},
            {"name": "B", "role": "active", "start_date": "2026-06-15", "end_date": None},
            {"name": "C", "role": "comparison", "start_date": "2026-01-01", "end_date": None},
        ]
    )
    assert len(warnings) == 1
    assert "A" in warnings[0] and "B" in warnings[0]
