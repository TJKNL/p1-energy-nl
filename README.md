# p1-energy-nl

Lightweight, open-source **Dutch P1 Energy, Dynamic vs Fixed Contract Comparison & Backup Dashboard** built with FastAPI, zero-CDN interactive SVG charts, and dual **SQLite / PostgreSQL** support.

Designed to run almost free on **Railway** (with Serverless App Sleep enabled on **both** the web app and PostgreSQL) paired with a zero-daemon Home Assistant push & cross-backup agent — or standalone directly on a Raspberry Pi / Linux server.

## Features

- **Monthly, Daily (+24h Drill-Down), and Yearly Overviews:** Compare your actual Dutch dynamic contract costs (`EPEX` spot + `inkoopvergoeding` + `energiebelasting` + `21% BTW` + `vaste leveringskosten`) against any fixed or variable benchmark offer.
- **Dutch Tax Rules Built-In (2025, 2026 & 2027):** Automatically switches `energiebelasting`, `vermindering energiebelasting`, and `netbeheerkosten` by local `Europe/Amsterdam` calendar year, including DST 23h/25h days and negative EPEX spot hours.
- **Break-Even Fixed Tariff Solver:** Shows the exact all-in `€/kWh` fixed tariff needed to beat your dynamic contract over any viewed period.
- **Today & Tomorrow Spot Prices (NL):** Fetches hourly EPEX electricity & TTF gas spot prices from EnergyZero (exact `inclBtw=false` precision + IPv4-safe client) and highlights the cheapest consecutive 2h & 3h appliance windows.
- **Contract Timeline & Management:** Track active contract periods, expiry countdowns, notice deadlines, overlap warnings, supplier presets (*Tibber*, *ANWB Energie*, *Zonneplan*, *Frank Energie*, *NextEnergy*, *EnergyZero*, *1-Year Fixed*, *Custom*), and editable tax tables.
- **Portable Verified Backups:** Exports atomic SQLite + CSV + JSON + SHA-256 manifest `.tar.gz` archives (works from both PostgreSQL and SQLite), supports 1-click browser downloads & safe restore with automatic `pre-restore` snapshots, GFS rotation (`14 daily / 8 weekly / 24 monthly`), and Home Assistant native backup age monitoring.
- **Multi-Integration P1 Auto-Discovery:** Automatically discovers **SlimmeLezer (ESPHome)**, **HA DSMR**, and **HomeWizard Energy P1** sensors (with optional `P1_*_ENTITY` overrides and `P1_SUBDEVICES` live power plugs).

## Architecture (Sleep-First Railway + Postgres)

- **Cloud (`main:app` + `Postgres`, both `sleepApplication: true`):**
  - Short-lived `psycopg` connections (no idle connection pool), DB-free `GET /health`, and lazy EnergyZero spot-price refresh allow both `p1-energy` and `Postgres` to sleep whenever idle (~97% of the day).
  - Protected by `DASHBOARD_PASSWORD` (HMAC-SHA256 `HttpOnly` cookie) and `INGEST_API_KEY` (`Authorization: Bearer` for ingestion & backup automation).
- **Home Assistant Host (zero resident daemon):**
  - `systemd/p1-energy-push.timer` runs 4× daily (`00:05, 06:05, 12:05, 18:05`), reads HA's SQLite DB strictly read-only (`?mode=ro`), and pushes hourly deltas + live wattage + HA backup age to `POST /api/ingest`.
  - `systemd/p1-energy-pull-backup.timer` runs nightly at `03:15`, triggers a Railway backup export, downloads it locally, verifies SHA-256, mirrors it, and rotates old archives via GFS.

## Quick Start: Railway + Postgres

1. Copy `.env.example` values into your Railway service variables (`DASHBOARD_PASSWORD`, `INGEST_API_KEY`, `SESSION_SECRET`, `TZ=Europe/Amsterdam`).
2. Add a Railway **PostgreSQL** service and wire `DATABASE_URL=${{Postgres.DATABASE_URL}}`.
3. Enable **Serverless (App Sleep)** on **both** the app service and PostgreSQL (and set healthcheck path to `/health`).
4. Deploy with Railpack (`uv.lock` + `.python-version` + `main:app` are auto-detected).

## Connecting Home Assistant

### Option A: Linux / Raspberry Pi Read-Only SQLite Agent (recommended)
```bash
cp agent.env.example ~/.config/p1-energy/agent.env
chmod 600 ~/.config/p1-energy/agent.env
# Fill in RAILWAY_URL, INGEST_API_KEY, and HA_DB_PATH

uv sync --locked
uv run python -m p1_energy.pi_agent --push --full
uv run python -m p1_energy.pi_agent --pull-backup

mkdir -p ~/.config/systemd/user
cp systemd/p1-energy-*.service systemd/p1-energy-*.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now p1-energy-push.timer p1-energy-pull-backup.timer
```

### Option B: Home Assistant OS (`rest_command` — no shell needed)
```yaml
rest_command:
  p1_energy_ingest:
    url: "https://your-service.up.railway.app/api/ingest"
    method: POST
    headers:
      Authorization: !secret p1_energy_bearer_header # "Bearer <INGEST_API_KEY>"
      Content-Type: "application/json"
    payload: >
      {
        "live": {
          "available": true,
          "power_consumed_w": {{ (states('sensor.p1_meter_active_power') | float(0)) | round(0) }},
          "devices": []
        },
        "hours": []
      }
```

## Local Development & Tests

```bash
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run pytest -v
```

## License

[MIT](LICENSE)
