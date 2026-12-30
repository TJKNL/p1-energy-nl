"""Portable SQLite backup exporter (SQLite/Postgres), SHA-256 manifest, GFS rotation & restore."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import tarfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from p1_energy.db import (
    SCHEMA_STATEMENTS_SQLITE,
    db_session,
    is_postgres_target,
    set_meta,
)

AMSTERDAM_TZ = ZoneInfo("Europe/Amsterdam")
BACKUP_NAME_RE = re.compile(r"^p1-energy-backup-(\d{4}-\d{2}-\d{2}_\d{6})\.tar\.gz$")

_CONTRACT_COLS = (
    "id",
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


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _export_hourly_csv(conn: sqlite3.Connection, dest: Path) -> int:
    rows = conn.execute(
        """
        SELECT u.hour_ts, u.elec_t1_kwh, u.elec_t2_kwh, u.elec_prod_t1_kwh,
               u.elec_prod_t2_kwh, u.gas_m3, u.is_partial,
               p.elec_spot_ex_vat, p.gas_spot_ex_vat
        FROM hourly_usage u
        LEFT JOIN spot_prices p ON p.hour_ts = u.hour_ts
        ORDER BY u.hour_ts ASC
        """
    ).fetchall()
    with open(dest, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "hour_ts",
                "amsterdam_datetime",
                "elec_t1_kwh",
                "elec_t2_kwh",
                "elec_prod_t1_kwh",
                "elec_prod_t2_kwh",
                "gas_m3",
                "is_partial",
                "elec_spot_ex_vat",
                "gas_spot_ex_vat",
            ]
        )
        for r in rows:
            dt_str = datetime.fromtimestamp(int(r[0]), tz=AMSTERDAM_TZ).isoformat()
            writer.writerow([r[0], dt_str, r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8]])
    return len(rows)


def _export_postgres_to_sqlite(pg_url: str, staged_db: Path) -> None:
    dst = sqlite3.connect(str(staged_db))
    try:
        for stmt in SCHEMA_STATEMENTS_SQLITE:
            dst.execute(stmt)
        with db_session(pg_url) as pg_conn:
            taxes = pg_conn.execute("SELECT * FROM nl_tax_rules ORDER BY year ASC").fetchall()
            contracts = pg_conn.execute("SELECT * FROM contracts ORDER BY id ASC").fetchall()
            usage = pg_conn.execute("SELECT * FROM hourly_usage ORDER BY hour_ts ASC").fetchall()
            spots = pg_conn.execute("SELECT * FROM spot_prices ORDER BY hour_ts ASC").fetchall()
            meta = pg_conn.execute("SELECT key, value, updated_at FROM sync_meta").fetchall()
            audit = pg_conn.execute(
                "SELECT id, contract_id, contract_name, action, summary, snapshot_json, created_at "
                "FROM contract_audit_log ORDER BY id ASC"
            ).fetchall()

        dst.executemany(
            """
            INSERT INTO nl_tax_rules (
                year, vat_rate, eb_elec_ex_vat, eb_gas_ex_vat,
                tax_credit_ex_vat, netbeheer_elec_year_inc_vat, netbeheer_gas_year_inc_vat
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    r["year"],
                    r["vat_rate"],
                    r["eb_elec_ex_vat"],
                    r["eb_gas_ex_vat"],
                    r["tax_credit_ex_vat"],
                    r["netbeheer_elec_year_inc_vat"],
                    r["netbeheer_gas_year_inc_vat"],
                )
                for r in taxes
            ],
        )
        col_list = ", ".join(_CONTRACT_COLS)
        placeholders = ", ".join(["?"] * len(_CONTRACT_COLS))
        dst.executemany(
            f"INSERT INTO contracts ({col_list}) VALUES ({placeholders})",
            [tuple(r[c] for c in _CONTRACT_COLS) for r in contracts],
        )
        dst.executemany(
            """
            INSERT INTO hourly_usage (
                hour_ts, elec_t1_kwh, elec_t2_kwh, elec_prod_t1_kwh,
                elec_prod_t2_kwh, gas_m3, is_partial, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    r["hour_ts"],
                    r["elec_t1_kwh"],
                    r["elec_t2_kwh"],
                    r["elec_prod_t1_kwh"],
                    r["elec_prod_t2_kwh"],
                    r["gas_m3"],
                    r["is_partial"],
                    r["updated_at"],
                )
                for r in usage
            ],
        )
        dst.executemany(
            """
            INSERT INTO spot_prices (
                hour_ts, elec_spot_ex_vat, gas_spot_ex_vat, source, updated_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            [
                (
                    r["hour_ts"],
                    r["elec_spot_ex_vat"],
                    r["gas_spot_ex_vat"],
                    r["source"],
                    r["updated_at"],
                )
                for r in spots
            ],
        )
        dst.executemany(
            "INSERT INTO sync_meta (key, value, updated_at) VALUES (?, ?, ?)",
            [(r["key"], r["value"], r["updated_at"]) for r in meta],
        )
        dst.executemany(
            """
            INSERT INTO contract_audit_log (
                id, contract_id, contract_name, action, summary, snapshot_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    r["id"],
                    r["contract_id"],
                    r["contract_name"],
                    r["action"],
                    r["summary"],
                    r["snapshot_json"],
                    r["created_at"],
                )
                for r in audit
            ],
        )
        dst.commit()
    finally:
        dst.close()


def _apply_gfs_rotation(backups_dir: Path) -> list[str]:
    """Keep 14 daily, 8 weekly (Sundays), and 24 monthly backups; move excess to rotated/."""
    archives = sorted(
        (p for p in backups_dir.iterdir() if p.is_file() and BACKUP_NAME_RE.match(p.name)),
        key=lambda p: p.name,
        reverse=True,
    )
    keep: set[Path] = set()
    kept_daily: set[str] = set()
    kept_weekly: set[str] = set()
    kept_monthly: set[str] = set()

    for path in archives:
        m = BACKUP_NAME_RE.match(path.name)
        if not m:
            continue
        dt = datetime.strptime(m.group(1), "%Y-%m-%d_%H%M%S")
        day_key = dt.strftime("%Y-%m-%d")
        week_key = f"{dt.isocalendar().year}-W{dt.isocalendar().week:02d}"
        month_key = dt.strftime("%Y-%m")

        keep_this = False
        if len(kept_daily) < 14 and day_key not in kept_daily:
            kept_daily.add(day_key)
            keep_this = True
        if len(kept_weekly) < 8 and dt.weekday() == 6 and week_key not in kept_weekly:
            kept_weekly.add(week_key)
            keep_this = True
        if len(kept_monthly) < 24 and month_key not in kept_monthly:
            kept_monthly.add(month_key)
            keep_this = True

        if keep_this:
            keep.add(path)

    rotated_names: list[str] = []
    rotated_dir = backups_dir / "rotated"
    for path in archives:
        if path not in keep:
            rotated_dir.mkdir(parents=True, exist_ok=True)
            dest = rotated_dir / path.name
            shutil.move(str(path), str(dest))
            manifest_sidecar = backups_dir / f"{path.name}.manifest.json"
            if manifest_sidecar.exists():
                shutil.move(str(manifest_sidecar), str(rotated_dir / manifest_sidecar.name))
            rotated_names.append(path.name)
    return rotated_names


def create_backup(
    db_target: Path | str,
    backups_dir: Path,
    backup_mirror_dir: Path,
    offsite_backup_dir: Path | None = None,
    reason: str = "scheduled",
) -> dict[str, Any]:
    """Create a portable verified SQLite + CSV + JSON backup archive from SQLite or Postgres."""
    backups_dir.mkdir(parents=True, exist_ok=True)
    backup_mirror_dir.mkdir(parents=True, exist_ok=True)

    now_local = datetime.now(AMSTERDAM_TZ)
    stamp = now_local.strftime("%Y-%m-%d_%H%M%S")
    archive_name = f"p1-energy-backup-{stamp}.tar.gz"
    staging_dir = backups_dir / f".tmp_{stamp}_{os.getpid()}"
    staging_dir.mkdir(parents=True, exist_ok=True)

    try:
        staged_db = staging_dir / "energy.db"
        if is_postgres_target(db_target):
            _export_postgres_to_sqlite(str(db_target), staged_db)
        else:
            src = sqlite3.connect(str(db_target), timeout=15.0)
            dst = sqlite3.connect(str(staged_db))
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()

        check_conn = sqlite3.connect(str(staged_db))
        try:
            integrity = check_conn.execute("PRAGMA integrity_check;").fetchone()[0]
            if integrity != "ok":
                raise RuntimeError(f"Backup integrity check failed: {integrity}")

            usage_stats = check_conn.execute(
                "SELECT COUNT(*), MIN(hour_ts), MAX(hour_ts) FROM hourly_usage"
            ).fetchone()
            spot_count = check_conn.execute("SELECT COUNT(*) FROM spot_prices").fetchone()[0]
            check_conn.row_factory = sqlite3.Row
            contracts = [
                dict(r)
                for r in check_conn.execute("SELECT * FROM contracts ORDER BY id ASC").fetchall()
            ]
            taxes = [
                dict(r)
                for r in check_conn.execute(
                    "SELECT * FROM nl_tax_rules ORDER BY year ASC"
                ).fetchall()
            ]
            audit_rows = [
                dict(r)
                for r in check_conn.execute(
                    "SELECT id, contract_id, contract_name, action, summary, created_at "
                    "FROM contract_audit_log ORDER BY id ASC"
                ).fetchall()
            ]
            csv_path = staging_dir / "hourly_energy_export.csv"
            csv_rows = _export_hourly_csv(check_conn, csv_path)
        finally:
            check_conn.close()

        json_path = staging_dir / "contracts_and_taxes.json"
        json_path.write_text(
            json.dumps(
                {
                    "exported_at": now_local.isoformat(),
                    "reason": reason,
                    "contracts": contracts,
                    "contract_audit_log": audit_rows,
                    "nl_tax_rules": taxes,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        files_meta = {}
        for fname in ("energy.db", "contracts_and_taxes.json", "hourly_energy_export.csv"):
            fpath = staging_dir / fname
            files_meta[fname] = {
                "size_bytes": fpath.stat().st_size,
                "sha256": _sha256_file(fpath),
            }

        min_iso = (
            datetime.fromtimestamp(int(usage_stats[1]), tz=AMSTERDAM_TZ).isoformat()
            if usage_stats[1] is not None
            else None
        )
        max_iso = (
            datetime.fromtimestamp(int(usage_stats[2]), tz=AMSTERDAM_TZ).isoformat()
            if usage_stats[2] is not None
            else None
        )
        manifest: dict[str, Any] = {
            "archive_name": archive_name,
            "created_at": now_local.isoformat(),
            "created_ts": int(time.time()),
            "reason": reason,
            "integrity_check": "ok",
            "counts": {
                "hourly_usage": int(usage_stats[0] or 0),
                "spot_prices": int(spot_count or 0),
                "contracts": len(contracts),
                "nl_tax_rules": len(taxes),
                "csv_rows": csv_rows,
            },
            "range": {"min_hour": min_iso, "max_hour": max_iso},
            "files": files_meta,
        }
        manifest_path = staging_dir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        tmp_archive = backups_dir / f".{archive_name}.tmp"
        final_archive = backups_dir / archive_name
        with tarfile.open(tmp_archive, "w:gz") as tf:
            for fname in (
                "energy.db",
                "contracts_and_taxes.json",
                "hourly_energy_export.csv",
                "manifest.json",
            ):
                tf.add(staging_dir / fname, arcname=fname)
        os.replace(tmp_archive, final_archive)

        archive_sha = _sha256_file(final_archive)
        manifest["archive_sha256"] = archive_sha
        manifest["archive_size_bytes"] = final_archive.stat().st_size

        sidecar = backups_dir / f"{archive_name}.manifest.json"
        sidecar.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        mirror_archive = backup_mirror_dir / "latest-p1-energy-backup.tar.gz"
        mirror_tmp = backup_mirror_dir / ".latest-p1-energy-backup.tar.gz.tmp"
        shutil.copy2(final_archive, mirror_tmp)
        os.replace(mirror_tmp, mirror_archive)
        shutil.copy2(json_path, backup_mirror_dir / "latest-contracts_and_taxes.json")

        offsite_status = None
        if offsite_backup_dir is not None:
            try:
                offsite_backup_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(final_archive, offsite_backup_dir / archive_name)
                offsite_status = str(offsite_backup_dir / archive_name)
            except OSError as exc:
                offsite_status = f"error: {exc}"
        manifest["offsite_copy"] = offsite_status

        rotated = _apply_gfs_rotation(backups_dir)
        manifest["rotated_count"] = len(rotated)

        with db_session(db_target) as conn:
            set_meta(conn, "last_backup_ts", str(manifest["created_ts"]))
            set_meta(conn, "last_backup_file", archive_name)
            set_meta(conn, "last_backup_sha256", archive_sha)

        return manifest
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)


def inspect_ha_backups(ha_backups_dir: Path) -> dict[str, Any]:
    if not ha_backups_dir.exists():
        return {"exists": False, "count": 0, "latest": None, "warning": "HA backups dir missing"}

    files = sorted(
        (
            p
            for p in ha_backups_dir.iterdir()
            if p.is_file() and (p.name.endswith(".tar.gz") or p.name.endswith(".tar"))
        ),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not files:
        return {"exists": True, "count": 0, "latest": None, "warning": "No HA backups found"}

    latest = files[0]
    stat = latest.stat()
    age_days = round((time.time() - stat.st_mtime) / 86400.0, 1)
    warning = f"Latest HA backup is {age_days} days old (> 7 days)." if age_days > 7.0 else None
    return {
        "exists": True,
        "path": str(ha_backups_dir),
        "count": len(files),
        "latest": {
            "filename": latest.name,
            "size_mib": round(stat.st_size / (1024 * 1024), 1),
            "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=AMSTERDAM_TZ).isoformat(),
            "age_days": age_days,
        },
        "warning": warning,
    }


def list_backups(
    backups_dir: Path,
    backup_mirror_dir: Path,
    ha_backups_dir: Path,
    offsite_backup_dir: Path | None = None,
) -> dict[str, Any]:
    backups_dir.mkdir(parents=True, exist_ok=True)
    snapshots: list[dict[str, Any]] = []
    for p in sorted(backups_dir.iterdir(), key=lambda x: x.name, reverse=True):
        if not p.is_file() or not BACKUP_NAME_RE.match(p.name):
            continue
        sidecar = backups_dir / f"{p.name}.manifest.json"
        if sidecar.exists():
            try:
                info = json.loads(sidecar.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                info = {"archive_name": p.name}
        else:
            info = {"archive_name": p.name}
        stat = p.stat()
        info.setdefault("archive_size_bytes", stat.st_size)
        info.setdefault(
            "created_at", datetime.fromtimestamp(stat.st_mtime, tz=AMSTERDAM_TZ).isoformat()
        )
        snapshots.append(info)

    mirror_file = backup_mirror_dir / "latest-p1-energy-backup.tar.gz"
    return {
        "retention_policy": "14 daily · 8 weekly (Sundays) · 24 monthly (GFS)",
        "backups_dir": str(backups_dir),
        "mirror_dir": str(backup_mirror_dir),
        "mirror_exists": mirror_file.exists(),
        "mirror_size_bytes": mirror_file.stat().st_size if mirror_file.exists() else None,
        "offsite_backup_dir": str(offsite_backup_dir) if offsite_backup_dir else None,
        "snapshot_count": len(snapshots),
        "latest": snapshots[0] if snapshots else None,
        "snapshots": snapshots,
        "home_assistant_backups": inspect_ha_backups(ha_backups_dir),
    }


def resolve_backup_path(backups_dir: Path, filename: str) -> Path:
    if not BACKUP_NAME_RE.match(filename):
        raise ValueError("Invalid backup filename.")
    path = (backups_dir / filename).resolve()
    if path.parent != backups_dir.resolve() or not path.exists():
        raise FileNotFoundError(f"Backup archive not found: {filename}")
    return path


def _restore_sqlite_to_postgres(incoming_db: Path, pg_url: str) -> None:
    src = sqlite3.connect(str(incoming_db))
    src.row_factory = sqlite3.Row
    try:
        taxes = src.execute("SELECT * FROM nl_tax_rules ORDER BY year ASC").fetchall()
        contracts = src.execute("SELECT * FROM contracts ORDER BY id ASC").fetchall()
        usage = src.execute("SELECT * FROM hourly_usage ORDER BY hour_ts ASC").fetchall()
        spots = src.execute("SELECT * FROM spot_prices ORDER BY hour_ts ASC").fetchall()
        has_audit = src.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='contract_audit_log'"
        ).fetchone()[0]
        audit = (
            src.execute(
                "SELECT id, contract_id, contract_name, action, summary, snapshot_json, created_at "
                "FROM contract_audit_log ORDER BY id ASC"
            ).fetchall()
            if has_audit
            else []
        )
    finally:
        src.close()

    with db_session(pg_url) as pg_conn:
        pg_conn.execute("DELETE FROM contract_audit_log")
        pg_conn.execute("DELETE FROM hourly_usage")
        pg_conn.execute("DELETE FROM spot_prices")
        pg_conn.execute("DELETE FROM contracts")
        pg_conn.execute("DELETE FROM nl_tax_rules")

        if taxes:
            pg_conn.executemany(
                """
                INSERT INTO nl_tax_rules (
                    year, vat_rate, eb_elec_ex_vat, eb_gas_ex_vat,
                    tax_credit_ex_vat, netbeheer_elec_year_inc_vat, netbeheer_gas_year_inc_vat
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        r["year"],
                        r["vat_rate"],
                        r["eb_elec_ex_vat"],
                        r["eb_gas_ex_vat"],
                        r["tax_credit_ex_vat"],
                        r["netbeheer_elec_year_inc_vat"],
                        r["netbeheer_gas_year_inc_vat"],
                    )
                    for r in taxes
                ],
            )
        if contracts:
            col_list = ", ".join(_CONTRACT_COLS)
            placeholders = ", ".join(["?"] * len(_CONTRACT_COLS))
            pg_conn.executemany(
                f"INSERT INTO contracts ({col_list}) VALUES ({placeholders})",
                [tuple(r[c] for c in _CONTRACT_COLS) for r in contracts],
            )
            pg_conn.execute(
                "SELECT setval(pg_get_serial_sequence('contracts', 'id'), "
                "COALESCE((SELECT MAX(id) FROM contracts), 1))"
            )
        if usage:
            pg_conn.executemany(
                """
                INSERT INTO hourly_usage (
                    hour_ts, elec_t1_kwh, elec_t2_kwh, elec_prod_t1_kwh,
                    elec_prod_t2_kwh, gas_m3, is_partial, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        r["hour_ts"],
                        r["elec_t1_kwh"],
                        r["elec_t2_kwh"],
                        r["elec_prod_t1_kwh"],
                        r["elec_prod_t2_kwh"],
                        r["gas_m3"],
                        r["is_partial"],
                        r["updated_at"],
                    )
                    for r in usage
                ],
            )
        if spots:
            pg_conn.executemany(
                """
                INSERT INTO spot_prices (
                    hour_ts, elec_spot_ex_vat, gas_spot_ex_vat, source, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (
                        r["hour_ts"],
                        r["elec_spot_ex_vat"],
                        r["gas_spot_ex_vat"],
                        r["source"],
                        r["updated_at"],
                    )
                    for r in spots
                ],
            )
        if audit:
            pg_conn.executemany(
                """
                INSERT INTO contract_audit_log (
                    id, contract_id, contract_name, action, summary, snapshot_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        r["id"],
                        r["contract_id"],
                        r["contract_name"],
                        r["action"],
                        r["summary"],
                        r["snapshot_json"],
                        r["created_at"],
                    )
                    for r in audit
                ],
            )
            pg_conn.execute(
                "SELECT setval(pg_get_serial_sequence('contract_audit_log', 'id'), "
                "COALESCE((SELECT MAX(id) FROM contract_audit_log), 1))"
            )


def restore_backup_bytes(
    raw_bytes: bytes,
    db_target: Path | str,
    backups_dir: Path,
    backup_mirror_dir: Path,
    offsite_backup_dir: Path | None = None,
) -> dict[str, Any]:
    """Verify SHA-256 + integrity_check, take a pre-restore backup, and atomically restore."""
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    staging_dir = backups_dir / f".restore_{stamp}_{os.getpid()}"
    staging_dir.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(raw_bytes), mode="r:gz") as tf:
            names = tf.getnames()
            for name in names:
                if name.startswith("/") or ".." in Path(name).parts:
                    raise ValueError(f"Unsafe archive member path: {name}")
            tf.extractall(staging_dir)

        manifest_file = staging_dir / "manifest.json"
        if not manifest_file.exists():
            raise ValueError("Backup archive is missing manifest.json")
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))

        incoming_db = staging_dir / "energy.db"
        if not incoming_db.exists():
            raise ValueError("Backup archive is missing energy.db")

        for fname, meta in (manifest.get("files") or {}).items():
            fpath = staging_dir / fname
            if not fpath.exists():
                raise ValueError(f"Archive missing expected file: {fname}")
            actual_sha = _sha256_file(fpath)
            if actual_sha != meta.get("sha256"):
                raise ValueError(f"SHA-256 mismatch for {fname}")

        check_conn = sqlite3.connect(str(incoming_db))
        try:
            integrity = check_conn.execute("PRAGMA integrity_check;").fetchone()[0]
            if integrity != "ok":
                raise ValueError(f"Incoming SQLite integrity check failed: {integrity}")
        finally:
            check_conn.close()

        safety = create_backup(
            db_target=db_target,
            backups_dir=backups_dir,
            backup_mirror_dir=backup_mirror_dir,
            offsite_backup_dir=offsite_backup_dir,
            reason="pre-restore",
        )

        if is_postgres_target(db_target):
            _restore_sqlite_to_postgres(incoming_db, str(db_target))
        else:
            src = sqlite3.connect(str(incoming_db))
            dst = sqlite3.connect(str(db_target), timeout=15.0)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()

        return {
            "status": "restored",
            "pre_restore_backup": safety["archive_name"],
            "restored_counts": manifest.get("counts"),
            "restored_from_created_at": manifest.get("created_at"),
        }
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
