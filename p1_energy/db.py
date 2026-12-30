"""Dual SQLite & PostgreSQL vault adapter, NL tax seeding, and default contracts."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Generator, Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SCHEMA_STATEMENTS_SQLITE: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS hourly_usage (
        hour_ts INTEGER PRIMARY KEY,
        elec_t1_kwh REAL NOT NULL DEFAULT 0.0,
        elec_t2_kwh REAL NOT NULL DEFAULT 0.0,
        elec_prod_t1_kwh REAL NOT NULL DEFAULT 0.0,
        elec_prod_t2_kwh REAL NOT NULL DEFAULT 0.0,
        gas_m3 REAL NOT NULL DEFAULT 0.0,
        is_partial INTEGER NOT NULL DEFAULT 0,
        updated_at INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS spot_prices (
        hour_ts INTEGER PRIMARY KEY,
        elec_spot_ex_vat REAL,
        gas_spot_ex_vat REAL,
        source TEXT NOT NULL DEFAULT 'energyzero',
        updated_at INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS nl_tax_rules (
        year INTEGER PRIMARY KEY,
        vat_rate REAL NOT NULL,
        eb_elec_ex_vat REAL NOT NULL,
        eb_gas_ex_vat REAL NOT NULL,
        tax_credit_ex_vat REAL NOT NULL,
        netbeheer_elec_year_inc_vat REAL NOT NULL,
        netbeheer_gas_year_inc_vat REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS contracts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        supplier TEXT NOT NULL,
        contract_type TEXT NOT NULL CHECK (contract_type IN ('dynamic', 'fixed', 'variable')),
        role TEXT NOT NULL CHECK (role IN ('active', 'comparison')),
        is_default_comparison INTEGER NOT NULL DEFAULT 0,
        start_date TEXT NOT NULL,
        end_date TEXT,
        notice_days INTEGER NOT NULL DEFAULT 30,
        dynamic_markup_elec_inc_vat REAL NOT NULL DEFAULT 0.0218,
        dynamic_markup_gas_inc_vat REAL NOT NULL DEFAULT 0.0800,
        fixed_rate_t1_inc_vat REAL NOT NULL DEFAULT 0.2600,
        fixed_rate_t2_inc_vat REAL NOT NULL DEFAULT 0.2750,
        fixed_feedin_rate_inc_vat REAL NOT NULL DEFAULT 0.0500,
        fixed_gas_rate_inc_vat REAL NOT NULL DEFAULT 1.3200,
        rates_include_eb INTEGER NOT NULL DEFAULT 1,
        monthly_fee_elec_inc_vat REAL NOT NULL DEFAULT 6.50,
        monthly_fee_gas_inc_vat REAL NOT NULL DEFAULT 6.50,
        welcome_bonus_inc_vat REAL NOT NULL DEFAULT 0.0,
        notes TEXT NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sync_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS contract_audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        contract_id INTEGER,
        contract_name TEXT NOT NULL,
        action TEXT NOT NULL,
        summary TEXT NOT NULL,
        snapshot_json TEXT NOT NULL,
        created_at INTEGER NOT NULL
    )
    """,
)

SCHEMA_STATEMENTS_PG: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS hourly_usage (
        hour_ts BIGINT PRIMARY KEY,
        elec_t1_kwh DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        elec_t2_kwh DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        elec_prod_t1_kwh DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        elec_prod_t2_kwh DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        gas_m3 DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        is_partial INTEGER NOT NULL DEFAULT 0,
        updated_at BIGINT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS spot_prices (
        hour_ts BIGINT PRIMARY KEY,
        elec_spot_ex_vat DOUBLE PRECISION,
        gas_spot_ex_vat DOUBLE PRECISION,
        source TEXT NOT NULL DEFAULT 'energyzero',
        updated_at BIGINT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS nl_tax_rules (
        year INTEGER PRIMARY KEY,
        vat_rate DOUBLE PRECISION NOT NULL,
        eb_elec_ex_vat DOUBLE PRECISION NOT NULL,
        eb_gas_ex_vat DOUBLE PRECISION NOT NULL,
        tax_credit_ex_vat DOUBLE PRECISION NOT NULL,
        netbeheer_elec_year_inc_vat DOUBLE PRECISION NOT NULL,
        netbeheer_gas_year_inc_vat DOUBLE PRECISION NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS contracts (
        id SERIAL PRIMARY KEY,
        name TEXT NOT NULL,
        supplier TEXT NOT NULL,
        contract_type TEXT NOT NULL CHECK (contract_type IN ('dynamic', 'fixed', 'variable')),
        role TEXT NOT NULL CHECK (role IN ('active', 'comparison')),
        is_default_comparison INTEGER NOT NULL DEFAULT 0,
        start_date TEXT NOT NULL,
        end_date TEXT,
        notice_days INTEGER NOT NULL DEFAULT 30,
        dynamic_markup_elec_inc_vat DOUBLE PRECISION NOT NULL DEFAULT 0.0218,
        dynamic_markup_gas_inc_vat DOUBLE PRECISION NOT NULL DEFAULT 0.0800,
        fixed_rate_t1_inc_vat DOUBLE PRECISION NOT NULL DEFAULT 0.2600,
        fixed_rate_t2_inc_vat DOUBLE PRECISION NOT NULL DEFAULT 0.2750,
        fixed_feedin_rate_inc_vat DOUBLE PRECISION NOT NULL DEFAULT 0.0500,
        fixed_gas_rate_inc_vat DOUBLE PRECISION NOT NULL DEFAULT 1.3200,
        rates_include_eb INTEGER NOT NULL DEFAULT 1,
        monthly_fee_elec_inc_vat DOUBLE PRECISION NOT NULL DEFAULT 6.50,
        monthly_fee_gas_inc_vat DOUBLE PRECISION NOT NULL DEFAULT 6.50,
        welcome_bonus_inc_vat DOUBLE PRECISION NOT NULL DEFAULT 0.0,
        notes TEXT NOT NULL DEFAULT '',
        created_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sync_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at BIGINT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS contract_audit_log (
        id SERIAL PRIMARY KEY,
        contract_id INTEGER,
        contract_name TEXT NOT NULL,
        action TEXT NOT NULL,
        summary TEXT NOT NULL,
        snapshot_json TEXT NOT NULL,
        created_at BIGINT NOT NULL
    )
    """,
)

DEFAULT_NL_TAX_RULES: tuple[tuple[int, float, float, float, float, float, float], ...] = (
    # year, vat_rate, eb_elec_ex_vat, eb_gas_ex_vat, tax_credit_ex_vat,
    # netbeheer_elec_year_inc_vat, netbeheer_gas_year_inc_vat
    (2025, 0.21, 0.10154, 0.57816, 524.95, 455.00, 245.00),
    (2026, 0.21, 0.09161, 0.60066, 519.80, 495.00, 260.00),
    (2027, 0.21, 0.08802, 0.61628, 519.58, 560.00, 295.00),
)

DEFAULT_CONTRACTS: tuple[dict[str, Any], ...] = (
    {
        "name": "NL Dynamisch Contract (Huidig)",
        "supplier": "Dynamisch (NL EPEX)",
        "contract_type": "dynamic",
        "role": "active",
        "is_default_comparison": 0,
        "start_date": "2026-03-01",
        "end_date": None,
        "notice_days": 30,
        "dynamic_markup_elec_inc_vat": 0.0218,
        "dynamic_markup_gas_inc_vat": 0.0800,
        "fixed_rate_t1_inc_vat": 0.2600,
        "fixed_rate_t2_inc_vat": 0.2750,
        "fixed_feedin_rate_inc_vat": 0.0500,
        "fixed_gas_rate_inc_vat": 1.3200,
        "rates_include_eb": 1,
        "monthly_fee_elec_inc_vat": 6.50,
        "monthly_fee_gas_inc_vat": 6.50,
        "welcome_bonus_inc_vat": 0.0,
        "notes": (
            "Standaard NL dynamisch tarief. Pas inkoopvergoeding, "
            "vaste kosten en startdatum aan naar jouw leverancier."
        ),
    },
    {
        "name": "NL 1-Jaar Vast (Referentie)",
        "supplier": "1-Jaar Vast Vergelijking",
        "contract_type": "fixed",
        "role": "comparison",
        "is_default_comparison": 1,
        "start_date": "2026-03-01",
        "end_date": "2027-02-28",
        "notice_days": 30,
        "dynamic_markup_elec_inc_vat": 0.0218,
        "dynamic_markup_gas_inc_vat": 0.0800,
        "fixed_rate_t1_inc_vat": 0.2600,
        "fixed_rate_t2_inc_vat": 0.2750,
        "fixed_feedin_rate_inc_vat": 0.0500,
        "fixed_gas_rate_inc_vat": 1.3200,
        "rates_include_eb": 1,
        "monthly_fee_elec_inc_vat": 7.50,
        "monthly_fee_gas_inc_vat": 7.50,
        "welcome_bonus_inc_vat": 0.0,
        "notes": "Referentie 1-jaar vast contract incl. energiebelasting en btw.",
    },
    {
        "name": "NL 3-Jaar Vast (Referentie)",
        "supplier": "3-Jaar Vast Vergelijking",
        "contract_type": "fixed",
        "role": "comparison",
        "is_default_comparison": 0,
        "start_date": "2026-01-01",
        "end_date": "2028-12-31",
        "notice_days": 30,
        "dynamic_markup_elec_inc_vat": 0.0218,
        "dynamic_markup_gas_inc_vat": 0.0800,
        "fixed_rate_t1_inc_vat": 0.2650,
        "fixed_rate_t2_inc_vat": 0.2800,
        "fixed_feedin_rate_inc_vat": 0.0500,
        "fixed_gas_rate_inc_vat": 1.3500,
        "rates_include_eb": 1,
        "monthly_fee_elec_inc_vat": 7.50,
        "monthly_fee_gas_inc_vat": 7.50,
        "welcome_bonus_inc_vat": 0.0,
        "notes": "Referentie 3-jaar vast contract incl. energiebelasting en btw.",
    },
)

NL_SUPPLIER_PRESETS: list[dict[str, Any]] = [
    {
        "id": "tibber",
        "label": "Tibber (Dynamisch)",
        "supplier": "Tibber",
        "contract_type": "dynamic",
        "dynamic_markup_elec_inc_vat": 0.0248,
        "dynamic_markup_gas_inc_vat": 0.0800,
        "monthly_fee_elec_inc_vat": 5.99,
        "monthly_fee_gas_inc_vat": 5.99,
        "notice_days": 30,
    },
    {
        "id": "anwb",
        "label": "ANWB Energie (Dynamisch)",
        "supplier": "ANWB Energie",
        "contract_type": "dynamic",
        "dynamic_markup_elec_inc_vat": 0.0218,
        "dynamic_markup_gas_inc_vat": 0.0800,
        "monthly_fee_elec_inc_vat": 6.50,
        "monthly_fee_gas_inc_vat": 6.50,
        "notice_days": 30,
    },
    {
        "id": "zonneplan",
        "label": "Zonneplan (Dynamisch)",
        "supplier": "Zonneplan",
        "contract_type": "dynamic",
        "dynamic_markup_elec_inc_vat": 0.0200,
        "dynamic_markup_gas_inc_vat": 0.0700,
        "monthly_fee_elec_inc_vat": 6.99,
        "monthly_fee_gas_inc_vat": 6.99,
        "notice_days": 30,
    },
    {
        "id": "frank",
        "label": "Frank Energie (Dynamisch)",
        "supplier": "Frank Energie",
        "contract_type": "dynamic",
        "dynamic_markup_elec_inc_vat": 0.0242,
        "dynamic_markup_gas_inc_vat": 0.0800,
        "monthly_fee_elec_inc_vat": 6.99,
        "monthly_fee_gas_inc_vat": 6.99,
        "notice_days": 30,
    },
    {
        "id": "nextenergy",
        "label": "NextEnergy (Dynamisch)",
        "supplier": "NextEnergy",
        "contract_type": "dynamic",
        "dynamic_markup_elec_inc_vat": 0.0242,
        "dynamic_markup_gas_inc_vat": 0.0750,
        "monthly_fee_elec_inc_vat": 5.99,
        "monthly_fee_gas_inc_vat": 5.99,
        "notice_days": 30,
    },
    {
        "id": "energyzero",
        "label": "EnergyZero (Dynamisch)",
        "supplier": "EnergyZero",
        "contract_type": "dynamic",
        "dynamic_markup_elec_inc_vat": 0.0218,
        "dynamic_markup_gas_inc_vat": 0.0750,
        "monthly_fee_elec_inc_vat": 6.00,
        "monthly_fee_gas_inc_vat": 6.00,
        "notice_days": 30,
    },
    {
        "id": "fixed_1y",
        "label": "NL 1-Jaar Vast (Template)",
        "supplier": "1-Jaar Vast Aanbod",
        "contract_type": "fixed",
        "fixed_rate_t1_inc_vat": 0.2550,
        "fixed_rate_t2_inc_vat": 0.2700,
        "fixed_feedin_rate_inc_vat": 0.0500,
        "fixed_gas_rate_inc_vat": 1.3000,
        "rates_include_eb": 1,
        "monthly_fee_elec_inc_vat": 7.50,
        "monthly_fee_gas_inc_vat": 7.50,
        "welcome_bonus_inc_vat": 150.0,
        "notice_days": 30,
    },
    {
        "id": "custom",
        "label": "Custom Contract",
        "supplier": "",
        "contract_type": "fixed",
        "fixed_rate_t1_inc_vat": 0.2600,
        "fixed_rate_t2_inc_vat": 0.2750,
        "fixed_feedin_rate_inc_vat": 0.0500,
        "fixed_gas_rate_inc_vat": 1.3200,
        "rates_include_eb": 1,
        "monthly_fee_elec_inc_vat": 6.50,
        "monthly_fee_gas_inc_vat": 6.50,
        "welcome_bonus_inc_vat": 0.0,
        "notice_days": 30,
    },
]

_CONTRACT_INSERT_COLS = (
    "name",
    "supplier",
    "contract_type",
    "role",
    "is_default_comparison",
    "start_date",
    "end_date",
    "notice_days",
    "dynamic_markup_elec_inc_vat",
    "dynamic_markup_gas_inc_vat",
    "fixed_rate_t1_inc_vat",
    "fixed_rate_t2_inc_vat",
    "fixed_feedin_rate_inc_vat",
    "fixed_gas_rate_inc_vat",
    "rates_include_eb",
    "monthly_fee_elec_inc_vat",
    "monthly_fee_gas_inc_vat",
    "welcome_bonus_inc_vat",
    "notes",
    "created_at",
    "updated_at",
)


def is_postgres_target(target: str | Path) -> bool:
    return isinstance(target, str) and target.startswith(("postgres://", "postgresql://"))


def translate_qmark_sql(sql: str) -> str:
    """Replace SQLite `?` placeholders with psycopg `%s`, preserving single-quoted literals."""
    out: list[str] = []
    in_single = False
    i = 0
    length = len(sql)
    while i < length:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_single and i + 1 < length and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single = not in_single
        elif ch == "?" and not in_single:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class HybridRow:
    """Row wrapper matching sqlite3.Row: supports row[0], row['col'], keys(), dict(row)."""

    __slots__ = ("_keys", "_values", "_map")

    def __init__(self, keys: tuple[str, ...], values: tuple[Any, ...]) -> None:
        self._keys = keys
        self._values = values
        self._map = dict(zip(keys, values, strict=False))

    def __getitem__(self, key: int | str) -> Any:
        if isinstance(key, int):
            return self._values[key]
        return self._map[key]

    def keys(self) -> tuple[str, ...]:
        return self._keys

    def __iter__(self) -> Iterator[Any]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)


class DBCursor:
    def __init__(self, raw_cursor: Any, is_pg: bool) -> None:
        self._cur = raw_cursor
        self._is_pg = is_pg

    def _wrap(self, row: Any) -> HybridRow | None:
        if row is None:
            return None
        if not self._is_pg:
            return row  # Already sqlite3.Row
        desc = self._cur.description
        keys = tuple(col.name for col in desc) if desc else ()
        return HybridRow(keys, tuple(row))

    def fetchone(self) -> Any:
        return self._wrap(self._cur.fetchone())

    def fetchall(self) -> list[Any]:
        rows = self._cur.fetchall()
        if not self._is_pg:
            return rows
        desc = self._cur.description
        keys = tuple(col.name for col in desc) if desc else ()
        return [HybridRow(keys, tuple(r)) for r in rows]


class DBConnection:
    def __init__(self, raw_conn: Any, is_pg: bool) -> None:
        self._conn = raw_conn
        self.is_postgres = is_pg

    def execute(self, sql: str, params: Sequence[Any] = ()) -> DBCursor:
        if self.is_postgres:
            cur = self._conn.cursor()
            cur.execute(translate_qmark_sql(sql), params)
            return DBCursor(cur, True)
        cur = self._conn.execute(sql, params)
        return DBCursor(cur, False)

    def executemany(self, sql: str, seq_of_params: Iterable[Sequence[Any]]) -> None:
        if self.is_postgres:
            cur = self._conn.cursor()
            cur.executemany(translate_qmark_sql(sql), seq_of_params)
            return
        self._conn.executemany(sql, seq_of_params)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


def connect_db(db_target: Path | str) -> DBConnection:
    if is_postgres_target(db_target):
        import psycopg

        delays = (0.6, 1.2, 2.0, 3.5)
        last_exc: Exception | None = None
        for attempt in range(len(delays) + 1):
            try:
                raw = psycopg.connect(str(db_target), connect_timeout=10)
                return DBConnection(raw, True)
            except psycopg.OperationalError as exc:
                last_exc = exc
                if attempt < len(delays):
                    time.sleep(delays[attempt])
        raise RuntimeError(f"Unable to connect to Postgres after wake retries: {last_exc}")

    db_path = Path(db_target)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    raw = sqlite3.connect(str(db_path), timeout=15.0)
    raw.row_factory = sqlite3.Row
    raw.execute("PRAGMA journal_mode=WAL;")
    raw.execute("PRAGMA synchronous=NORMAL;")
    raw.execute("PRAGMA foreign_keys=ON;")
    raw.execute("PRAGMA busy_timeout=5000;")
    return DBConnection(raw, False)


@contextmanager
def db_session(db_target: Path | str) -> Generator[DBConnection, None, None]:
    conn = connect_db(db_target)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_target: Path | str) -> None:
    now = int(time.time())
    stmts = SCHEMA_STATEMENTS_PG if is_postgres_target(db_target) else SCHEMA_STATEMENTS_SQLITE
    with db_session(db_target) as conn:
        for stmt in stmts:
            conn.execute(stmt)
        conn.executemany(
            """
            INSERT INTO nl_tax_rules (
                year, vat_rate, eb_elec_ex_vat, eb_gas_ex_vat,
                tax_credit_ex_vat, netbeheer_elec_year_inc_vat, netbeheer_gas_year_inc_vat
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (year) DO NOTHING
            """,
            DEFAULT_NL_TAX_RULES,
        )
        existing_contracts = int(conn.execute("SELECT COUNT(*) FROM contracts").fetchone()[0])
        if existing_contracts == 0:
            placeholders = ", ".join(["?"] * len(_CONTRACT_INSERT_COLS))
            col_list = ", ".join(_CONTRACT_INSERT_COLS)
            for c in DEFAULT_CONTRACTS:
                row_data = {**c, "created_at": now, "updated_at": now}
                conn.execute(
                    f"INSERT INTO contracts ({col_list}) VALUES ({placeholders})",
                    tuple(row_data[col] for col in _CONTRACT_INSERT_COLS),
                )
        existing_audit = int(conn.execute("SELECT COUNT(*) FROM contract_audit_log").fetchone()[0])
        if existing_audit == 0:
            actives = conn.execute(
                "SELECT * FROM contracts WHERE role = 'active' ORDER BY start_date ASC, id ASC"
            ).fetchall()
            for r in actives:
                rec = dict(r)
                log_contract_audit(
                    conn,
                    int(rec["id"]),
                    str(rec["name"]),
                    "created",
                    (
                        f"Seeded {rec['contract_type']} active contract "
                        f"({rec['start_date']} → {rec.get('end_date') or 'open'})"
                    ),
                    rec,
                )


def set_meta(conn: DBConnection, key: str, value: str) -> None:
    now = int(time.time())
    conn.execute(
        """
        INSERT INTO sync_meta (key, value, updated_at) VALUES (?, ?, ?)
        ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """,
        (key, value, now),
    )


def get_all_meta(conn: DBConnection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM sync_meta").fetchall()
    return {str(row["key"]): str(row["value"]) for row in rows}


def fetch_tax_rules(conn: DBConnection) -> dict[int, dict[str, Any]]:
    rows = conn.execute("SELECT * FROM nl_tax_rules ORDER BY year ASC").fetchall()
    return {int(r["year"]): dict(r) for r in rows}


def fetch_contracts(conn: DBConnection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT * FROM contracts
        ORDER BY CASE WHEN role = 'active' THEN 0 ELSE 1 END, start_date DESC, id ASC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def log_contract_audit(
    conn: DBConnection,
    contract_id: int | None,
    contract_name: str,
    action: str,
    summary: str,
    snapshot: dict[str, Any],
) -> None:
    now = int(time.time())
    conn.execute(
        """
        INSERT INTO contract_audit_log (
            contract_id, contract_name, action, summary, snapshot_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (contract_id, contract_name, action, summary, json.dumps(snapshot, default=str), now),
    )


def fetch_contract_audit_log(conn: DBConnection, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, contract_id, contract_name, action, summary, created_at
        FROM contract_audit_log
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def detect_active_overlaps(contracts: list[dict[str, Any]]) -> list[str]:
    active = sorted(
        (c for c in contracts if c.get("role") == "active"),
        key=lambda x: (x["start_date"], x.get("end_date") or "9999-12-31"),
    )
    warnings: list[str] = []
    for idx in range(len(active) - 1):
        curr = active[idx]
        nxt = active[idx + 1]
        curr_end = curr.get("end_date") or "9999-12-31"
        if curr_end >= nxt["start_date"]:
            warnings.append(
                f"Active contract overlap: '{curr['name']}' ({curr['start_date']} → "
                f"{curr.get('end_date') or 'open'}) overlaps '{nxt['name']}' "
                f"({nxt['start_date']} → {nxt.get('end_date') or 'open'})."
            )
    return warnings
