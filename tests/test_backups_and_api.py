"""Tests for auth middleware, remote ingest, backup hot snapshot/restore, and API endpoints."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from p1_energy.api import create_app
from p1_energy.config import Settings


def _test_settings(tmp_path: Path) -> Settings:
    return Settings(
        host="127.0.0.1",
        port=8080,
        data_dir=tmp_path,
        db_path=tmp_path / "energy.db",
        database_url="",
        backups_dir=tmp_path / "backups",
        backup_mirror_dir=tmp_path / "mirror",
        offsite_backup_dir=None,
        ha_db_path=tmp_path / "missing_ha.db",
        ha_backups_dir=tmp_path / "missing_ha_backups",
        static_dir=Path(__file__).resolve().parent.parent / "static",
        ha_sync_interval_sec=300,
        price_sync_interval_sec=1800,
        backfill_start_iso="2026-03-01T00:00:00Z",
        timezone="Europe/Amsterdam",
        dashboard_password="test-dash-password",
        ingest_api_key="test-ingest-key-xyz",
        session_secret="test-session-secret-123",
    )


def test_auth_ingest_backup_and_restore(tmp_path: Path) -> None:
    cfg = _test_settings(tmp_path)
    app = create_app(cfg, enable_background_sync=False, enable_lazy_sync=False)
    client = TestClient(app)

    # Public healthcheck works without auth.
    assert client.get("/health").json() == {"status": "ok"}

    # Unauthenticated UI redirects to /login; API returns 401.
    r_root = client.get("/", follow_redirects=False)
    assert r_root.status_code == 302
    assert r_root.headers["location"] == "/login"
    assert client.get("/api/overview").status_code == 401

    # Bearer key ingests P1 hours + live state.
    bearer = {"Authorization": "Bearer test-ingest-key-xyz"}
    r_ing = client.post(
        "/api/ingest",
        headers=bearer,
        json={
            "hours": [
                {
                    "hour_ts": 1775001600,
                    "elec_t1_kwh": 1.2,
                    "elec_t2_kwh": 0.8,
                    "gas_m3": 0.3,
                    "is_partial": 0,
                }
            ],
            "live": {"available": True, "power_consumed_w": 320, "devices": []},
            "ha_backups": {"exists": True, "count": 1, "latest": None, "warning": None},
        },
    )
    assert r_ing.status_code == 200
    assert r_ing.json()["total_hours"] == 1

    # Bad password rejected; valid password sets session cookie.
    assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401
    r_login = client.post("/api/auth/login", json={"password": "test-dash-password"})
    assert r_login.status_code == 200

    # Cookie now authenticates overview, live, and CSV export.
    ov = client.get("/api/overview?granularity=monthly&scope=both")
    assert ov.status_code == 200
    assert ov.json()["summary"]["elec_total_kwh"] == 2.0
    assert client.get("/api/live").json()["p1"]["power_consumed_w"] == 320
    assert client.get("/api/live").json()["cloud_mode"] is True
    assert client.get("/api/export/csv?granularity=monthly").status_code == 200

    # Create verified backup, download it, record ack-pull, add contract, restore, verify rollback.
    b_res = client.post("/api/backups/run", headers=bearer)
    assert b_res.status_code == 200
    manifest = b_res.json()
    archive_name = manifest["archive_name"]
    assert manifest["integrity_check"] == "ok"

    dl = client.get(f"/api/backups/download/{archive_name}", headers=bearer)
    assert dl.status_code == 200
    archive_bytes = dl.content

    ack = client.post(
        "/api/backups/ack-pull",
        headers=bearer,
        json={"archive_name": archive_name, "sha256": manifest["archive_sha256"]},
    )
    assert ack.status_code == 200
    b_list = client.get("/api/backups").json()
    assert b_list["pi_offsite_mirror"]["archive_name"] == archive_name

    # Mutate contract list, verify contract history & audit log, then restore original archive.
    c_list = client.get("/api/contracts").json()
    assert len(c_list["history"]) == 1
    assert c_list["history"][0]["stats"]["elec_kwh"] == 2.0
    assert len(c_list["audit_log"]) >= 1

    c_new = client.post(
        "/api/contracts",
        json={
            "name": "Temp Offer",
            "supplier": "Test",
            "contract_type": "fixed",
            "role": "comparison",
            "start_date": "2026-04-01",
        },
    )
    assert c_new.status_code == 201
    new_id = c_new.json()["contract"]["id"]
    c_upd = client.put(
        f"/api/contracts/{new_id}",
        json={
            "name": "Temp Offer",
            "supplier": "Test",
            "contract_type": "fixed",
            "role": "comparison",
            "start_date": "2026-04-01",
            "end_date": "2026-12-31",
        },
    )
    assert c_upd.status_code == 200
    c_after = client.get("/api/contracts").json()
    assert len(c_after["contracts"]) == 4
    actions = {a["action"] for a in c_after["audit_log"]}
    assert {"created", "ended"}.issubset(actions)

    rest = client.post(
        "/api/backups/restore",
        content=archive_bytes,
        headers={"Content-Type": "application/gzip"},
    )
    assert rest.status_code == 200
    assert rest.json()["status"] == "restored"
    assert len(client.get("/api/contracts").json()["contracts"]) == 3
