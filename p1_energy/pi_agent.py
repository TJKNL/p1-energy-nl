"""Zero-daemon Raspberry Pi push agent and off-cloud verified backup puller."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import shutil
import ssl
import urllib.parse
from pathlib import Path
from typing import Any

from p1_energy.backups import _apply_gfs_rotation, _sha256_file
from p1_energy.ha_sync import extract_ha_payload
from p1_energy.prices import IPv4HTTPSConnection

BATCH_SIZE = 2000
DEFAULT_ENV_FILE = Path.home() / ".config" / "p1-energy" / "agent.env"


_PASSTHROUGH_ENV_KEYS = (
    "P1_ELEC_T1_ENTITY",
    "P1_ELEC_T2_ENTITY",
    "P1_ELEC_PROD_T1_ENTITY",
    "P1_ELEC_PROD_T2_ENTITY",
    "P1_GAS_ENTITY",
    "P1_POWER_CONSUMED_ENTITY",
    "P1_POWER_PRODUCED_ENTITY",
    "P1_SUBDEVICES",
)


def load_agent_env(env_file: Path = DEFAULT_ENV_FILE) -> dict[str, str]:
    values: dict[str, str] = {}
    if env_file.exists():
        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    for key in (
        "RAILWAY_URL",
        "INGEST_API_KEY",
        "HA_DB_PATH",
        "HA_BACKUPS_DIR",
        "LOCAL_DATA_DIR",
        *_PASSTHROUGH_ENV_KEYS,
    ):
        if os.environ.get(key):
            values[key] = os.environ[key]
        elif key in _PASSTHROUGH_ENV_KEYS and key in values:
            os.environ[key] = values[key]
    return values


def _http_request(
    base_url: str,
    method: str,
    path: str,
    api_key: str,
    body_json: dict[str, Any] | None = None,
    timeout: float = 45.0,
) -> tuple[int, bytes]:
    parsed = urllib.parse.urlparse(base_url)
    host = parsed.hostname
    if not host:
        raise ValueError(f"Invalid RAILWAY_URL: {base_url}")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    headers = {
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "p1-energy-pi-agent/0.1",
    }
    body_bytes: bytes | None = None
    if body_json is not None:
        body_bytes = json.dumps(body_json).encode("utf-8")
        headers["Content-Type"] = "application/json"

    if parsed.scheme == "https":
        ctx = ssl.create_default_context()
        # Force IPv4 to avoid unrouted IPv6 connect hangs on the Raspberry Pi.
        conn: http.client.HTTPConnection = IPv4HTTPSConnection(
            host, port, timeout=timeout, context=ctx
        )
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)

    try:
        conn.request(method, path, body=body_bytes, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, data
    finally:
        conn.close()


def push_to_railway(env: dict[str, str], full: bool = False) -> dict[str, Any]:
    railway_url = env.get("RAILWAY_URL", "").rstrip("/")
    api_key = env.get("INGEST_API_KEY", "")
    if not railway_url or not api_key:
        raise RuntimeError(
            "RAILWAY_URL and INGEST_API_KEY must be set in agent.env or environment."
        )

    ha_db = Path(env.get("HA_DB_PATH", str(Path.home() / "homeassistant" / "home-assistant_v2.db")))
    ha_backups = Path(env.get("HA_BACKUPS_DIR", str(Path.home() / "homeassistant" / "backups")))
    local_dir = Path(env.get("LOCAL_DATA_DIR", str(Path.home() / ".local" / "share" / "p1-energy")))
    local_dir.mkdir(parents=True, exist_ok=True)
    state_file = local_dir / "push_state.json"

    since_ts = 0
    if not full and state_file.exists():
        try:
            since_ts = int(
                json.loads(state_file.read_text(encoding="utf-8")).get("last_closed_hour_ts", 0)
            )
        except Exception:
            since_ts = 0

    payload = extract_ha_payload(ha_db, ha_backups, since_closed_ts=since_ts)
    hours = payload["hours"]
    batches: list[list[dict[str, Any]]] = (
        [hours[i : i + BATCH_SIZE] for i in range(0, len(hours), BATCH_SIZE)] if hours else [[]]
    )

    total_upserted = 0
    server_total = 0
    for idx, batch in enumerate(batches):
        is_last = idx == len(batches) - 1
        req_body: dict[str, Any] = {"hours": batch}
        if is_last:
            req_body["live"] = payload["live"]
            req_body["ha_backups"] = payload["ha_backups"]
        status, raw = _http_request(
            railway_url, "POST", "/api/ingest", api_key, req_body, timeout=90.0
        )
        if status != 200:
            raise RuntimeError(
                f"Ingest batch {idx + 1}/{len(batches)} failed: HTTP {status} {raw[:200]!r}"
            )
        resp_obj = json.loads(raw.decode("utf-8"))
        total_upserted += int(resp_obj.get("upserted", 0))
        server_total = int(resp_obj.get("total_hours", 0))

    max_closed = int(payload.get("max_closed_hour_ts") or since_ts)
    tmp_state = state_file.with_suffix(".json.tmp")
    tmp_state.write_text(
        json.dumps({"last_closed_hour_ts": max_closed}, indent=2), encoding="utf-8"
    )
    os.replace(tmp_state, state_file)

    return {
        "batches": len(batches),
        "pushed_hours": total_upserted,
        "railway_total_hours": server_total,
        "last_closed_hour_ts": max_closed,
    }


def pull_backup_from_railway(env: dict[str, str]) -> dict[str, Any]:
    railway_url = env.get("RAILWAY_URL", "").rstrip("/")
    api_key = env.get("INGEST_API_KEY", "")
    if not railway_url or not api_key:
        raise RuntimeError(
            "RAILWAY_URL and INGEST_API_KEY must be set in agent.env or environment."
        )

    local_dir = Path(env.get("LOCAL_DATA_DIR", str(Path.home() / ".local" / "share" / "p1-energy")))
    backups_dir = local_dir / "backups"
    mirror_dir = local_dir / "backup-mirror"
    backups_dir.mkdir(parents=True, exist_ok=True)
    mirror_dir.mkdir(parents=True, exist_ok=True)

    status, raw = _http_request(railway_url, "POST", "/api/backups/run", api_key, {})
    if status != 200:
        raise RuntimeError(f"Remote backup trigger failed: HTTP {status} {raw[:200]!r}")
    manifest = json.loads(raw.decode("utf-8"))
    archive_name = manifest["archive_name"]
    expected_sha = manifest["archive_sha256"]

    dl_path = f"/api/backups/download/{urllib.parse.quote(archive_name)}"
    status, archive_bytes = _http_request(railway_url, "GET", dl_path, api_key, timeout=90.0)
    if status != 200:
        raise RuntimeError(f"Backup download failed: HTTP {status}")

    tmp_dest = backups_dir / f".{archive_name}.tmp"
    final_dest = backups_dir / archive_name
    tmp_dest.write_bytes(archive_bytes)
    actual_sha = _sha256_file(tmp_dest)
    if actual_sha != expected_sha:
        raise RuntimeError(f"Downloaded backup SHA-256 mismatch: {actual_sha} != {expected_sha}")
    os.replace(tmp_dest, final_dest)

    sidecar = backups_dir / f"{archive_name}.manifest.json"
    sidecar.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    mirror_tmp = mirror_dir / ".latest-p1-energy-backup.tar.gz.tmp"
    mirror_final = mirror_dir / "latest-p1-energy-backup.tar.gz"
    shutil.copy2(final_dest, mirror_tmp)
    os.replace(mirror_tmp, mirror_final)

    rotated = _apply_gfs_rotation(backups_dir)

    ack_status, ack_raw = _http_request(
        railway_url,
        "POST",
        "/api/backups/ack-pull",
        api_key,
        {"archive_name": archive_name, "sha256": actual_sha},
    )
    if ack_status != 200:
        raise RuntimeError(f"Ack-pull failed: HTTP {ack_status} {ack_raw[:200]!r}")

    return {
        "archive_name": archive_name,
        "size_bytes": len(archive_bytes),
        "sha256": actual_sha,
        "saved_to": str(final_dest),
        "rotated_count": len(rotated),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="p1-energy Raspberry Pi push & backup-pull agent")
    parser.add_argument(
        "--push", action="store_true", help="Push HA P1 deltas + live telemetry to Railway"
    )
    parser.add_argument(
        "--full", action="store_true", help="Push full HA history instead of incremental"
    )
    parser.add_argument(
        "--pull-backup",
        action="store_true",
        help="Trigger Railway backup and pull verified copy to Pi",
    )
    parser.add_argument("--env-file", default=str(DEFAULT_ENV_FILE), help="Path to agent.env")
    args = parser.parse_args()

    env = load_agent_env(Path(args.env_file))
    out: dict[str, Any] = {}
    if args.push:
        out["push"] = push_to_railway(env, full=args.full)
    if args.pull_backup:
        out["pull_backup"] = pull_backup_from_railway(env)
    if not out:
        parser.error("Specify --push and/or --pull-backup")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
