"""IPv4-forced EnergyZero NL EPEX electricity & TTF gas spot price client."""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from p1_energy.db import db_session, set_meta

ENERGYZERO_HOST = "api.energyzero.nl"
ENERGYZERO_PATH = "/v1/energyprices"
CHUNK_DAYS = 20  # EnergyZero rejects ranges > 30 days with HTTP 400.


class IPv4HTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection forced to AF_INET to prevent IPv6 connect hangs on the Pi."""

    def connect(self) -> None:
        infos = socket.getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_STREAM)
        last_err: OSError | None = None
        for af, socktype, proto, _canonname, sockaddr in infos:
            sock = socket.socket(af, socktype, proto)
            try:
                sock.settimeout(self.timeout)
                sock.connect(sockaddr)
                if self._tunnel_host:
                    self.sock = sock
                    self._tunnel()
                server_hostname = self._tunnel_host if self._tunnel_host else self.host
                self.sock = self._context.wrap_socket(sock, server_hostname=server_hostname)
                return
            except OSError as exc:
                last_err = exc
                sock.close()
        if last_err is not None:
            raise last_err
        raise OSError(f"No IPv4 address resolved for {self.host}")


def _iso_z(dt: datetime, end_of_second: bool = False) -> str:
    dt_utc = dt.astimezone(UTC)
    if end_of_second:
        return dt_utc.strftime("%Y-%m-%dT%H:%M:%S.999Z")
    return dt_utc.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _parse_iso_hour_ts(raw: str) -> int:
    normalized = raw.replace("Z", "+00:00")
    dt = datetime.fromisoformat(normalized).astimezone(UTC)
    return (int(dt.timestamp()) // 3600) * 3600


def fetch_energyzero_window(
    from_dt: datetime,
    till_dt: datetime,
    usage_type: int,
    timeout: float = 10.0,
) -> list[tuple[int, float]]:
    """Fetch hourly NL spot prices excl. BTW (inclBtw=false for 7-decimal precision)."""
    query = urlencode(
        {
            "fromDate": _iso_z(from_dt),
            "tillDate": _iso_z(till_dt, end_of_second=True),
            "interval": 4,
            "usageType": usage_type,
            "inclBtw": "false",
        }
    )
    context = ssl.create_default_context()
    conn = IPv4HTTPSConnection(ENERGYZERO_HOST, 443, timeout=timeout, context=context)
    try:
        conn.request(
            "GET",
            f"{ENERGYZERO_PATH}?{query}",
            headers={"User-Agent": "p1-energy/0.1 (local Raspberry Pi dashboard)"},
        )
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", errors="replace")
        if resp.status != 200:
            raise RuntimeError(f"EnergyZero HTTP {resp.status}: {body[:200]}")
        payload = json.loads(body)
    finally:
        conn.close()

    prices: list[tuple[int, float]] = []
    for item in payload.get("Prices") or []:
        reading_date = item.get("readingDate")
        price = item.get("price")
        if reading_date is None or price is None:
            continue
        prices.append((_parse_iso_hour_ts(reading_date), float(price)))
    return prices


def sync_spot_prices(
    db_target: Path | str,
    backfill_start_iso: str = "2026-03-01T00:00:00Z",
    force_full: bool = False,
    fetcher: Callable[[datetime, datetime, int], list[tuple[int, float]]] | None = None,
) -> dict[str, Any]:
    """Backfill missing 20-day spot price chunks and refresh today/tomorrow day-ahead prices."""
    fetch_fn = fetcher or fetch_energyzero_window
    now = int(time.time())
    now_utc = datetime.fromtimestamp(now, tz=UTC).replace(minute=0, second=0, microsecond=0)
    today_utc = now_utc.replace(hour=0)
    end_utc = today_utc + timedelta(days=2) - timedelta(seconds=1)

    default_start = datetime.fromisoformat(backfill_start_iso.replace("Z", "+00:00")).astimezone(
        UTC
    )

    with db_session(db_target) as conn:
        row = conn.execute("SELECT MIN(hour_ts) FROM hourly_usage").fetchone()
        if row and row[0] is not None:
            usage_start = datetime.fromtimestamp(int(row[0]) - 48 * 3600, tz=UTC).replace(
                minute=0, second=0, microsecond=0
            )
            start_utc = min(default_start, usage_start)
        else:
            start_utc = default_start

        existing_rows = conn.execute(
            """
            SELECT hour_ts, elec_spot_ex_vat, gas_spot_ex_vat
            FROM spot_prices
            WHERE hour_ts >= ?
            """,
            (int(start_utc.timestamp()),),
        ).fetchall()
        have_elec = {int(r[0]) for r in existing_rows if r[1] is not None}
        have_gas = {int(r[0]) for r in existing_rows if r[2] is not None}

    windows: list[tuple[datetime, datetime]] = []
    refresh_cutoff = today_utc - timedelta(hours=24)

    cursor = start_utc
    while cursor < end_utc:
        win_end = min(cursor + timedelta(days=CHUNK_DAYS) - timedelta(seconds=1), end_utc)
        windows.append((cursor, win_end))
        cursor = win_end + timedelta(seconds=1)

    elec_upserts: dict[int, float] = {}
    gas_upserts: dict[int, float] = {}
    fetched_windows = 0
    errors: list[str] = []

    for win_start, win_end in windows:
        # Always refresh the recent/day-ahead window; skip complete historical windows.
        is_recent = win_end >= refresh_cutoff
        expected_end = min(win_end, now_utc)
        if not force_full and not is_recent and expected_end > win_start:
            exp_hours = int((expected_end - win_start).total_seconds() // 3600) + 1
            ws = int(win_start.timestamp())
            we = int(expected_end.timestamp())
            elec_count = sum(1 for ts in have_elec if ws <= ts <= we)
            gas_count = sum(1 for ts in have_gas if ws <= ts <= we)
            if elec_count >= exp_hours - 2 and gas_count >= exp_hours - 2:
                continue

        fetched_windows += 1
        try:
            for ts, price in fetch_fn(win_start, win_end, 1):
                elec_upserts[ts] = price
        except Exception as exc:
            errors.append(f"elec {win_start.date()}..{win_end.date()}: {exc}")

        try:
            for ts, price in fetch_fn(win_start, win_end, 3):
                gas_upserts[ts] = price
        except Exception as exc:
            errors.append(f"gas {win_start.date()}..{win_end.date()}: {exc}")

    all_ts = sorted(set(elec_upserts.keys()) | set(gas_upserts.keys()))
    batch_params = [(ts, elec_upserts.get(ts), gas_upserts.get(ts), now) for ts in all_ts]
    with db_session(db_target) as conn:
        if batch_params:
            conn.executemany(
                """
                INSERT INTO spot_prices (
                    hour_ts, elec_spot_ex_vat, gas_spot_ex_vat, source, updated_at
                )
                VALUES (?, ?, ?, 'energyzero', ?)
                ON CONFLICT(hour_ts) DO UPDATE SET
                    elec_spot_ex_vat = COALESCE(
                        excluded.elec_spot_ex_vat, spot_prices.elec_spot_ex_vat
                    ),
                    gas_spot_ex_vat = COALESCE(
                        excluded.gas_spot_ex_vat, spot_prices.gas_spot_ex_vat
                    ),
                    updated_at = excluded.updated_at
                """,
                batch_params,
            )
        set_meta(conn, "last_price_sync_ts", str(now))
        set_meta(conn, "last_price_sync_error", "; ".join(errors[:3]) if errors else "")

        summary = conn.execute(
            """
            SELECT
                COUNT(*) AS total_rows,
                SUM(CASE WHEN elec_spot_ex_vat IS NOT NULL THEN 1 ELSE 0 END) AS elec_rows,
                SUM(CASE WHEN gas_spot_ex_vat IS NOT NULL THEN 1 ELSE 0 END) AS gas_rows,
                MIN(hour_ts) AS min_ts,
                MAX(hour_ts) AS max_ts
            FROM spot_prices
            """
        ).fetchone()

    return {
        "windows_fetched": fetched_windows,
        "elec_upserted": len(elec_upserts),
        "gas_upserted": len(gas_upserts),
        "total_rows": int(summary["total_rows"] or 0),
        "elec_rows": int(summary["elec_rows"] or 0),
        "gas_rows": int(summary["gas_rows"] or 0),
        "min_hour_ts": summary["min_ts"],
        "max_hour_ts": summary["max_ts"],
        "errors": errors,
    }
