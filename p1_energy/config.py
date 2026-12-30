"""Environment-based configuration for p1-energy."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    data_dir: Path
    db_path: Path
    database_url: str
    backups_dir: Path
    backup_mirror_dir: Path
    offsite_backup_dir: Path | None
    ha_db_path: Path
    ha_backups_dir: Path
    static_dir: Path
    ha_sync_interval_sec: int
    price_sync_interval_sec: int
    backfill_start_iso: str
    timezone: str
    dashboard_password: str
    ingest_api_key: str
    session_secret: str

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith(("postgres://", "postgresql://"))

    @property
    def db_target(self) -> str | Path:
        return self.database_url if self.is_postgres else self.db_path

    @property
    def auth_enabled(self) -> bool:
        return bool(self.dashboard_password or self.ingest_api_key)


def load_settings() -> Settings:
    database_url = os.environ.get("DATABASE_URL", "").strip()
    raw_data_dir = os.environ.get("DATA_DIR", "").strip()
    if raw_data_dir:
        data_dir = Path(raw_data_dir).expanduser()
    elif database_url:
        # Ephemeral staging directory on Railway (no persistent volume needed).
        data_dir = Path("/tmp/p1-energy")
    else:
        data_dir = Path.home() / ".local" / "share" / "p1-energy"

    db_path = Path(os.environ.get("DB_PATH", str(data_dir / "energy.db"))).expanduser()
    backups_dir = Path(os.environ.get("BACKUPS_DIR", str(data_dir / "backups"))).expanduser()
    backup_mirror_dir = Path(
        os.environ.get("BACKUP_MIRROR_DIR", str(data_dir / "backup-mirror"))
    ).expanduser()
    raw_offsite = os.environ.get("OFFSITE_BACKUP_DIR", "").strip()
    offsite_backup_dir = Path(raw_offsite).expanduser() if raw_offsite else None

    project_root = Path(__file__).resolve().parent.parent
    return Settings(
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8080")),
        data_dir=data_dir,
        db_path=db_path,
        database_url=database_url,
        backups_dir=backups_dir,
        backup_mirror_dir=backup_mirror_dir,
        offsite_backup_dir=offsite_backup_dir,
        ha_db_path=Path(
            os.environ.get(
                "HA_DB_PATH", str(Path.home() / "homeassistant" / "home-assistant_v2.db")
            )
        ).expanduser(),
        ha_backups_dir=Path(
            os.environ.get("HA_BACKUPS_DIR", str(Path.home() / "homeassistant" / "backups"))
        ).expanduser(),
        static_dir=project_root / "static",
        ha_sync_interval_sec=max(60, int(os.environ.get("HA_SYNC_INTERVAL_SEC", "300"))),
        price_sync_interval_sec=max(300, int(os.environ.get("PRICE_SYNC_INTERVAL_SEC", "3600"))),
        backfill_start_iso=os.environ.get("BACKFILL_START_ISO", "2026-03-01T00:00:00Z"),
        timezone=os.environ.get("TZ_NAME", "Europe/Amsterdam"),
        dashboard_password=os.environ.get("DASHBOARD_PASSWORD", ""),
        ingest_api_key=os.environ.get("INGEST_API_KEY", ""),
        session_secret=os.environ.get("SESSION_SECRET", ""),
    )
