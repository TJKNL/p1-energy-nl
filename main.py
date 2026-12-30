"""Entrypoint for p1-energy web server (Railpack `main:app`) and CLI sync/backup commands."""

from __future__ import annotations

import argparse
import json

import uvicorn

from p1_energy.api import app
from p1_energy.backups import create_backup
from p1_energy.config import load_settings
from p1_energy.db import init_db
from p1_energy.ha_sync import sync_from_home_assistant
from p1_energy.prices import sync_spot_prices

__all__ = ["app", "main"]


def main() -> None:
    parser = argparse.ArgumentParser(description="NL P1 Energy Dashboard & Backup Vault")
    parser.add_argument(
        "--sync-once", action="store_true", help="Sync HA P1 + NL spot prices and exit"
    )
    parser.add_argument(
        "--force-prices", action="store_true", help="Force re-fetch all spot windows"
    )
    parser.add_argument(
        "--backup-now", action="store_true", help="Create a verified backup snapshot"
    )
    parser.add_argument(
        "--backup-reason", default="cli", help="Reason label recorded in backup manifest"
    )
    args = parser.parse_args()

    cfg = load_settings()
    init_db(cfg.db_target)

    if args.sync_once or args.backup_now:
        out: dict[str, object] = {}
        if args.sync_once:
            if cfg.ha_db_path.exists() and not cfg.is_postgres:
                out["ha_sync"] = sync_from_home_assistant(cfg.ha_db_path, cfg.db_path)
            out["price_sync"] = sync_spot_prices(
                cfg.db_target, cfg.backfill_start_iso, force_full=args.force_prices
            )
        if args.backup_now:
            out["backup"] = create_backup(
                db_target=cfg.db_target,
                backups_dir=cfg.backups_dir,
                backup_mirror_dir=cfg.backup_mirror_dir,
                offsite_backup_dir=cfg.offsite_backup_dir,
                reason=args.backup_reason,
            )
        print(json.dumps(out, indent=2))
        return

    uvicorn.run(
        "main:app",
        host=cfg.host,
        port=cfg.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
