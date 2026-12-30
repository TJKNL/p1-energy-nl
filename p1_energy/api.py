"""FastAPI server, REST API endpoints, auth middleware, and sleep-friendly lazy price sync."""

from __future__ import annotations

import csv
import io
import json
import logging
import subprocess
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from p1_energy.auth import (
    LOGIN_PAGE_HTML,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SEC,
    create_session_token,
    is_authenticated,
    is_https_request,
    verify_password,
)
from p1_energy.backups import (
    create_backup,
    inspect_ha_backups,
    list_backups,
    resolve_backup_path,
    restore_backup_bytes,
)
from p1_energy.config import Settings, load_settings
from p1_energy.db import (
    NL_SUPPLIER_PRESETS,
    db_session,
    detect_active_overlaps,
    fetch_contract_audit_log,
    fetch_contracts,
    fetch_tax_rules,
    get_all_meta,
    init_db,
    log_contract_audit,
    set_meta,
)
from p1_energy.ha_sync import get_live_p1, sync_from_home_assistant
from p1_energy.prices import sync_spot_prices
from p1_energy.pricing_engine import (
    compute_contract_history,
    compute_day_detail,
    compute_overview,
    compute_spot_forecast,
    contract_period_status,
    resolve_active_contract,
)

logger = logging.getLogger("p1_energy")
AMSTERDAM_TZ = ZoneInfo("Europe/Amsterdam")


class ContractPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    supplier: str = Field(default="", max_length=120)
    contract_type: Literal["dynamic", "fixed", "variable"] = "fixed"
    role: Literal["active", "comparison"] = "comparison"
    is_default_comparison: bool = False
    start_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    notice_days: int = Field(default=30, ge=0, le=365)
    dynamic_markup_elec_inc_vat: float = Field(default=0.0218, ge=-0.5, le=1.0)
    dynamic_markup_gas_inc_vat: float = Field(default=0.0800, ge=-0.5, le=2.0)
    fixed_rate_t1_inc_vat: float = Field(default=0.2600, ge=-0.5, le=3.0)
    fixed_rate_t2_inc_vat: float = Field(default=0.2750, ge=-0.5, le=3.0)
    fixed_feedin_rate_inc_vat: float = Field(default=0.0500, ge=-0.5, le=2.0)
    fixed_gas_rate_inc_vat: float = Field(default=1.3200, ge=-0.5, le=10.0)
    rates_include_eb: bool = True
    monthly_fee_elec_inc_vat: float = Field(default=6.50, ge=0.0, le=200.0)
    monthly_fee_gas_inc_vat: float = Field(default=6.50, ge=0.0, le=200.0)
    welcome_bonus_inc_vat: float = Field(default=0.0, ge=0.0, le=5000.0)
    notes: str = Field(default="", max_length=1000)


class TaxRulePayload(BaseModel):
    vat_rate: float = Field(..., ge=0.0, le=0.5)
    eb_elec_ex_vat: float = Field(..., ge=0.0, le=1.0)
    eb_gas_ex_vat: float = Field(..., ge=0.0, le=5.0)
    tax_credit_ex_vat: float = Field(..., ge=0.0, le=5000.0)
    netbeheer_elec_year_inc_vat: float = Field(..., ge=0.0, le=5000.0)
    netbeheer_gas_year_inc_vat: float = Field(..., ge=0.0, le=5000.0)


class LoginPayload(BaseModel):
    password: str = Field(..., min_length=1, max_length=256)


class HourlyUsageItem(BaseModel):
    hour_ts: int
    elec_t1_kwh: float = 0.0
    elec_t2_kwh: float = 0.0
    elec_prod_t1_kwh: float = 0.0
    elec_prod_t2_kwh: float = 0.0
    gas_m3: float = 0.0
    is_partial: int = 0


class IngestPayload(BaseModel):
    hours: list[HourlyUsageItem] = Field(default_factory=list)
    live: dict[str, Any] | None = None
    ha_backups: dict[str, Any] | None = None


class AckPullPayload(BaseModel):
    archive_name: str = Field(..., min_length=1, max_length=200)
    sha256: str = Field(..., min_length=1, max_length=128)


def _load_joined_usage(settings: Settings) -> list[dict[str, Any]]:
    with db_session(settings.db_target) as conn:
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
    return [dict(r) for r in rows]


def _load_spot_rows(settings: Settings, since_ts: int) -> list[dict[str, Any]]:
    with db_session(settings.db_target) as conn:
        rows = conn.execute(
            """
            SELECT hour_ts, elec_spot_ex_vat, gas_spot_ex_vat
            FROM spot_prices
            WHERE hour_ts >= ?
            ORDER BY hour_ts ASC
            """,
            (since_ts,),
        ).fetchall()
    return [dict(r) for r in rows]


def _get_timer_status() -> dict[str, Any]:
    try:
        active = subprocess.run(
            ["systemctl", "--user", "is-active", "p1-energy-pull-backup.timer"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        next_run = subprocess.run(
            [
                "systemctl",
                "--user",
                "show",
                "p1-energy-pull-backup.timer",
                "-p",
                "NextElapseUSecRealtime",
                "--value",
            ],
            capture_output=True,
            text=True,
            timeout=2,
        )
        return {
            "active": active.stdout.strip() == "active",
            "state": active.stdout.strip() or "unknown",
            "next_run": next_run.stdout.strip() or None,
        }
    except Exception:
        return {"active": False, "state": "unavailable", "next_run": None}


def create_app(
    settings: Settings | None = None,
    enable_background_sync: bool = False,
    enable_lazy_sync: bool = True,
) -> FastAPI:
    cfg = settings or load_settings()
    _ = enable_background_sync
    db_initialized = False

    def _ensure_db_ready() -> None:
        nonlocal db_initialized
        if not db_initialized:
            init_db(cfg.db_target)
            db_initialized = True

    def _maybe_sync_prices(max_age_sec: int = 3600, force: bool = False) -> dict[str, Any] | None:
        _ensure_db_ready()
        if not force:
            with db_session(cfg.db_target) as conn:
                spot_cnt = int(conn.execute("SELECT COUNT(*) FROM spot_prices").fetchone()[0])
                meta = get_all_meta(conn)
            last_ts = int(meta["last_price_sync_ts"]) if meta.get("last_price_sync_ts") else 0
            if spot_cnt > 0 and (int(time.time()) - last_ts) < max_age_sec:
                return None
        try:
            return sync_spot_prices(cfg.db_target, cfg.backfill_start_iso)
        except Exception as exc:
            logger.warning("Lazy spot price sync failed: %s", exc)
            return {"error": str(exc)}

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # No infinite background loops or startup DB queries so Railway + Postgres can sleep.
        yield

    app = FastAPI(title="p1-energy", version="0.1.0", lifespan=lifespan)
    app.state.settings = cfg

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next: Any) -> Response:
        path = request.url.path
        if not cfg.auth_enabled or path in (
            "/health",
            "/login",
            "/api/auth/login",
            "/api/auth/logout",
        ):
            return await call_next(request)
        if is_authenticated(request, cfg):
            return await call_next(request)
        accept = request.headers.get("accept", "")
        if path == "/" or ("text/html" in accept and not path.startswith("/api/")):
            return RedirectResponse(url="/login", status_code=302)
        return JSONResponse({"detail": "Unauthorized"}, status_code=401)

    @app.get("/health")
    def public_health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/login", response_class=HTMLResponse)
    def login_page() -> HTMLResponse:
        return HTMLResponse(LOGIN_PAGE_HTML)

    @app.post("/api/auth/login")
    def login_submit(payload: LoginPayload, request: Request) -> JSONResponse:
        if not cfg.auth_enabled:
            return JSONResponse({"status": "ok"})
        if not verify_password(payload.password, cfg):
            return JSONResponse({"detail": "Invalid password"}, status_code=401)
        token = create_session_token(cfg)
        resp = JSONResponse({"status": "ok"})
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            max_age=SESSION_TTL_SEC,
            httponly=True,
            samesite="lax",
            secure=is_https_request(request),
            path="/",
        )
        return resp

    @app.post("/api/auth/logout")
    def logout_submit() -> JSONResponse:
        resp = JSONResponse({"status": "ok"})
        resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return resp

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        _ensure_db_ready()
        with db_session(cfg.db_target) as conn:
            u_cnt = conn.execute("SELECT COUNT(*) FROM hourly_usage").fetchone()[0]
            s_cnt = conn.execute("SELECT COUNT(*) FROM spot_prices").fetchone()[0]
            meta = get_all_meta(conn)
        return {
            "status": "ok",
            "db_backend": "postgres" if cfg.is_postgres else "sqlite",
            "db_hours": int(u_cnt),
            "spot_hours": int(s_cnt),
            "last_ha_sync": int(meta["last_ha_sync_ts"]) if meta.get("last_ha_sync_ts") else None,
            "last_price_sync": (
                int(meta["last_price_sync_ts"]) if meta.get("last_price_sync_ts") else None
            ),
            "last_backup": int(meta["last_backup_ts"]) if meta.get("last_backup_ts") else None,
            "last_ha_sync_error": meta.get("last_ha_sync_error") or None,
            "last_price_sync_error": meta.get("last_price_sync_error") or None,
        }

    @app.get("/api/live")
    def live_status() -> dict[str, Any]:
        _ensure_db_ready()
        now_local = datetime.now(AMSTERDAM_TZ)
        today_str = now_local.date().isoformat()
        today_start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        since_ts = int((today_start - timedelta(hours=2)).timestamp())

        with db_session(cfg.db_target) as conn:
            contracts = fetch_contracts(conn)
            tax_rules = fetch_tax_rules(conn)
            meta = get_all_meta(conn)
            today_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT u.hour_ts, u.elec_t1_kwh, u.elec_t2_kwh, u.elec_prod_t1_kwh,
                           u.elec_prod_t2_kwh, u.gas_m3, u.is_partial,
                           p.elec_spot_ex_vat, p.gas_spot_ex_vat
                    FROM hourly_usage u
                    LEFT JOIN spot_prices p ON p.hour_ts = u.hour_ts
                    WHERE u.hour_ts >= ?
                    ORDER BY u.hour_ts ASC
                    """,
                    (since_ts,),
                ).fetchall()
            ]
            spot_rows = [
                dict(r)
                for r in conn.execute(
                    (
                        "SELECT hour_ts, elec_spot_ex_vat, gas_spot_ex_vat "
                        "FROM spot_prices WHERE hour_ts >= ?"
                    ),
                    (since_ts,),
                ).fetchall()
            ]

        if cfg.ha_db_path.exists():
            live_p1 = get_live_p1(cfg.ha_db_path)
        else:
            raw_live = meta.get("pushed_live_p1")
            if raw_live:
                try:
                    live_p1 = json.loads(raw_live)
                except json.JSONDecodeError:
                    live_p1 = {"available": False, "power_consumed_w": None, "devices": []}
            else:
                live_p1 = {
                    "available": False,
                    "power_consumed_w": None,
                    "power_produced_w": None,
                    "meter_t1_kwh": None,
                    "meter_t2_kwh": None,
                    "meter_gas_m3": None,
                    "last_updated_ts": None,
                    "devices": [],
                }

        active_c = resolve_active_contract(contracts, today_str)
        day_detail = compute_day_detail(today_rows, today_str, contracts, tax_rules, scope="both")
        today_elec_kwh = sum(h["elec_total_kwh"] for h in day_detail["hours"])
        today_gas_m3 = sum(h["gas_m3"] for h in day_detail["hours"])
        today_cost_both = sum(h["active_cost"] for h in day_detail["hours"])
        day_elec_only = compute_day_detail(
            today_rows, today_str, contracts, tax_rules, scope="elec"
        )
        today_cost_elec = sum(h["active_cost"] for h in day_elec_only["hours"])

        forecast = compute_spot_forecast(spot_rows, contracts, tax_rules)
        return {
            "now_iso": now_local.isoformat(),
            "cloud_mode": not cfg.ha_db_path.exists(),
            "auth_enabled": cfg.auth_enabled,
            "p1": live_p1,
            "current_price": forecast["current"],
            "best_window_2h": forecast["best_window_2h"],
            "avg_today_all_in": forecast["avg_today_all_in"],
            "min_all_in": forecast["min_all_in"],
            "max_all_in": forecast["max_all_in"],
            "today": {
                "date": today_str,
                "elec_kwh": round(today_elec_kwh, 2),
                "gas_m3": round(today_gas_m3, 2),
                "elec_cost_eur": round(today_cost_elec, 2),
                "total_cost_eur": round(today_cost_both, 2),
            },
            "active_contract": contract_period_status(active_c, now_local.date()),
            "contract_overlap_warnings": detect_active_overlaps(contracts),
            "last_ha_sync": int(meta["last_ha_sync_ts"]) if meta.get("last_ha_sync_ts") else None,
            "last_price_sync": (
                int(meta["last_price_sync_ts"]) if meta.get("last_price_sync_ts") else None
            ),
            "last_backup": int(meta["last_backup_ts"]) if meta.get("last_backup_ts") else None,
        }

    @app.get("/api/overview")
    def overview(
        granularity: str = Query(default="monthly"),
        scope: str = Query(default="elec"),
        bill_mode: str = Query(default="supplier"),
        compare_id: int | None = Query(default=None),
        month: str | None = Query(default=None),
        year: int | None = Query(default=None),
    ) -> dict[str, Any]:
        _ensure_db_ready()
        if enable_lazy_sync and (not cfg.ha_db_path.exists() or cfg.is_postgres):
            _maybe_sync_prices(max_age_sec=3 * 3600)
        joined = _load_joined_usage(cfg)
        with db_session(cfg.db_target) as conn:
            contracts = fetch_contracts(conn)
            tax_rules = fetch_tax_rules(conn)
        return compute_overview(
            joined_rows=joined,
            contracts=contracts,
            tax_rules=tax_rules,
            granularity=granularity,
            scope=scope,
            bill_mode=bill_mode,
            compare_id=compare_id,
            month_filter=month,
            year_filter=year,
        )

    @app.get("/api/day/{date_str}")
    def day_detail(
        date_str: str,
        compare_id: int | None = Query(default=None),
        scope: str = Query(default="elec"),
    ) -> dict[str, Any]:
        _ensure_db_ready()
        try:
            target = date.fromisoformat(date_str)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid date format (YYYY-MM-DD)") from exc

        start_utc = (
            int(datetime(target.year, target.month, target.day, tzinfo=AMSTERDAM_TZ).timestamp())
            - 7200
        )
        end_utc = start_utc + 32 * 3600
        with db_session(cfg.db_target) as conn:
            contracts = fetch_contracts(conn)
            tax_rules = fetch_tax_rules(conn)
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT u.hour_ts, u.elec_t1_kwh, u.elec_t2_kwh, u.elec_prod_t1_kwh,
                           u.elec_prod_t2_kwh, u.gas_m3, u.is_partial,
                           p.elec_spot_ex_vat, p.gas_spot_ex_vat
                    FROM hourly_usage u
                    LEFT JOIN spot_prices p ON p.hour_ts = u.hour_ts
                    WHERE u.hour_ts >= ? AND u.hour_ts <= ?
                    ORDER BY u.hour_ts ASC
                    """,
                    (start_utc, end_utc),
                ).fetchall()
            ]
        return compute_day_detail(rows, date_str, contracts, tax_rules, compare_id, scope)

    @app.get("/api/spot-forecast")
    def spot_forecast() -> dict[str, Any]:
        _ensure_db_ready()
        if enable_lazy_sync and (not cfg.ha_db_path.exists() or cfg.is_postgres):
            _maybe_sync_prices(max_age_sec=3600)
        now_local = datetime.now(AMSTERDAM_TZ)
        today_start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        since_ts = int((today_start - timedelta(hours=3)).timestamp())
        spot_rows = _load_spot_rows(cfg, since_ts)
        with db_session(cfg.db_target) as conn:
            contracts = fetch_contracts(conn)
            tax_rules = fetch_tax_rules(conn)
        return compute_spot_forecast(spot_rows, contracts, tax_rules)

    @app.get("/api/presets")
    def presets() -> list[dict[str, Any]]:
        return NL_SUPPLIER_PRESETS

    @app.get("/api/contracts")
    def list_contracts() -> dict[str, Any]:
        _ensure_db_ready()
        joined = _load_joined_usage(cfg)
        with db_session(cfg.db_target) as conn:
            contracts = fetch_contracts(conn)
            tax_rules = fetch_tax_rules(conn)
            audit_log = fetch_contract_audit_log(conn, 50)
        today_d = datetime.now(AMSTERDAM_TZ).date()
        enriched = []
        for c in contracts:
            item = dict(c)
            item["is_default_comparison"] = bool(c["is_default_comparison"])
            item["rates_include_eb"] = bool(c["rates_include_eb"])
            item["period"] = contract_period_status(c, today_d)
            enriched.append(item)
        return {
            "contracts": enriched,
            "history": compute_contract_history(joined, contracts, tax_rules, today_d),
            "audit_log": audit_log,
            "overlap_warnings": detect_active_overlaps(contracts),
        }

    def _validate_contract_dates(payload: ContractPayload) -> None:
        if payload.end_date and payload.end_date < payload.start_date:
            raise HTTPException(status_code=400, detail="end_date cannot be before start_date.")

    @app.post("/api/contracts", status_code=201)
    def create_contract(payload: ContractPayload) -> dict[str, Any]:
        _ensure_db_ready()
        _validate_contract_dates(payload)
        now = int(time.time())
        with db_session(cfg.db_target) as conn:
            if payload.is_default_comparison:
                conn.execute("UPDATE contracts SET is_default_comparison = 0")
            cur = conn.execute(
                """
                INSERT INTO contracts (
                    name, supplier, contract_type, role, is_default_comparison,
                    start_date, end_date, notice_days,
                    dynamic_markup_elec_inc_vat, dynamic_markup_gas_inc_vat,
                    fixed_rate_t1_inc_vat, fixed_rate_t2_inc_vat,
                    fixed_feedin_rate_inc_vat, fixed_gas_rate_inc_vat,
                    rates_include_eb, monthly_fee_elec_inc_vat, monthly_fee_gas_inc_vat,
                    welcome_bonus_inc_vat, notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    payload.name.strip(),
                    payload.supplier.strip(),
                    payload.contract_type,
                    payload.role,
                    1 if payload.is_default_comparison else 0,
                    payload.start_date,
                    payload.end_date,
                    payload.notice_days,
                    payload.dynamic_markup_elec_inc_vat,
                    payload.dynamic_markup_gas_inc_vat,
                    payload.fixed_rate_t1_inc_vat,
                    payload.fixed_rate_t2_inc_vat,
                    payload.fixed_feedin_rate_inc_vat,
                    payload.fixed_gas_rate_inc_vat,
                    1 if payload.rates_include_eb else 0,
                    payload.monthly_fee_elec_inc_vat,
                    payload.monthly_fee_gas_inc_vat,
                    payload.welcome_bonus_inc_vat,
                    payload.notes.strip(),
                    now,
                    now,
                ),
            )
            new_id = int(cur.fetchone()["id"])
            contracts = fetch_contracts(conn)
            created = dict(
                conn.execute("SELECT * FROM contracts WHERE id = ?", (new_id,)).fetchone()
            )
            log_contract_audit(
                conn,
                new_id,
                str(created["name"]),
                "created",
                (
                    f"Created {created['contract_type']} ({created['role']}) "
                    f"{created['start_date']} → {created.get('end_date') or 'open'}"
                ),
                created,
            )
        created["is_default_comparison"] = bool(created["is_default_comparison"])
        created["rates_include_eb"] = bool(created["rates_include_eb"])
        return {"contract": created, "overlap_warnings": detect_active_overlaps(contracts)}

    @app.put("/api/contracts/{contract_id}")
    def update_contract(contract_id: int, payload: ContractPayload) -> dict[str, Any]:
        _ensure_db_ready()
        _validate_contract_dates(payload)
        now = int(time.time())
        with db_session(cfg.db_target) as conn:
            existing_row = conn.execute(
                "SELECT * FROM contracts WHERE id = ?", (contract_id,)
            ).fetchone()
            if not existing_row:
                raise HTTPException(status_code=404, detail="Contract not found")
            before = dict(existing_row)
            if payload.is_default_comparison:
                conn.execute("UPDATE contracts SET is_default_comparison = 0")
            conn.execute(
                """
                UPDATE contracts SET
                    name = ?, supplier = ?, contract_type = ?, role = ?,
                    is_default_comparison = ?, start_date = ?, end_date = ?, notice_days = ?,
                    dynamic_markup_elec_inc_vat = ?, dynamic_markup_gas_inc_vat = ?,
                    fixed_rate_t1_inc_vat = ?, fixed_rate_t2_inc_vat = ?,
                    fixed_feedin_rate_inc_vat = ?, fixed_gas_rate_inc_vat = ?,
                    rates_include_eb = ?, monthly_fee_elec_inc_vat = ?,
                    monthly_fee_gas_inc_vat = ?, welcome_bonus_inc_vat = ?,
                    notes = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    payload.name.strip(),
                    payload.supplier.strip(),
                    payload.contract_type,
                    payload.role,
                    1 if payload.is_default_comparison else 0,
                    payload.start_date,
                    payload.end_date,
                    payload.notice_days,
                    payload.dynamic_markup_elec_inc_vat,
                    payload.dynamic_markup_gas_inc_vat,
                    payload.fixed_rate_t1_inc_vat,
                    payload.fixed_rate_t2_inc_vat,
                    payload.fixed_feedin_rate_inc_vat,
                    payload.fixed_gas_rate_inc_vat,
                    1 if payload.rates_include_eb else 0,
                    payload.monthly_fee_elec_inc_vat,
                    payload.monthly_fee_gas_inc_vat,
                    payload.welcome_bonus_inc_vat,
                    payload.notes.strip(),
                    now,
                    contract_id,
                ),
            )
            contracts = fetch_contracts(conn)
            updated = dict(
                conn.execute("SELECT * FROM contracts WHERE id = ?", (contract_id,)).fetchone()
            )
            tracked = (
                "role",
                "contract_type",
                "start_date",
                "end_date",
                "dynamic_markup_elec_inc_vat",
                "dynamic_markup_gas_inc_vat",
                "fixed_rate_t1_inc_vat",
                "fixed_rate_t2_inc_vat",
                "fixed_gas_rate_inc_vat",
                "monthly_fee_elec_inc_vat",
                "monthly_fee_gas_inc_vat",
                "welcome_bonus_inc_vat",
            )
            diffs = [
                f"{k}: {before.get(k)} → {updated.get(k)}"
                for k in tracked
                if before.get(k) != updated.get(k)
            ]
            action = (
                "ended"
                if before.get("end_date") is None and updated.get("end_date") is not None
                else "updated"
            )
            summary = "; ".join(diffs) if diffs else "Updated contract details"
            log_contract_audit(conn, contract_id, str(updated["name"]), action, summary, updated)
        updated["is_default_comparison"] = bool(updated["is_default_comparison"])
        updated["rates_include_eb"] = bool(updated["rates_include_eb"])
        return {"contract": updated, "overlap_warnings": detect_active_overlaps(contracts)}

    @app.delete("/api/contracts/{contract_id}")
    def delete_contract(contract_id: int) -> dict[str, Any]:
        _ensure_db_ready()
        with db_session(cfg.db_target) as conn:
            total = conn.execute("SELECT COUNT(*) FROM contracts").fetchone()[0]
            if total <= 1:
                raise HTTPException(status_code=400, detail="Cannot delete the last contract.")
            existing = conn.execute(
                "SELECT * FROM contracts WHERE id = ?", (contract_id,)
            ).fetchone()
            if not existing:
                raise HTTPException(status_code=404, detail="Contract not found")
            before = dict(existing)
            if before["role"] == "active":
                active_cnt = conn.execute(
                    "SELECT COUNT(*) FROM contracts WHERE role = 'active'"
                ).fetchone()[0]
                if active_cnt <= 1:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            "Cannot delete the only active contract. "
                            "Edit it or add a replacement first."
                        ),
                    )
            conn.execute("DELETE FROM contracts WHERE id = ?", (contract_id,))
            log_contract_audit(
                conn,
                contract_id,
                str(before["name"]),
                "deleted",
                (
                    f"Deleted {before['contract_type']} contract "
                    f"({before['start_date']} → {before.get('end_date') or 'open'})"
                ),
                before,
            )
        return {"deleted_id": contract_id}

    @app.get("/api/taxes")
    def list_taxes() -> list[dict[str, Any]]:
        _ensure_db_ready()
        with db_session(cfg.db_target) as conn:
            rules = fetch_tax_rules(conn)
        out = []
        for yr in sorted(rules.keys()):
            r = dict(rules[yr])
            mult = 1.0 + float(r["vat_rate"])
            r["eb_elec_inc_vat"] = round(float(r["eb_elec_ex_vat"]) * mult, 5)
            r["eb_gas_inc_vat"] = round(float(r["eb_gas_ex_vat"]) * mult, 5)
            r["tax_credit_inc_vat"] = round(float(r["tax_credit_ex_vat"]) * mult, 2)
            out.append(r)
        return out

    @app.put("/api/taxes/{year}")
    def upsert_tax(year: int, payload: TaxRulePayload) -> dict[str, Any]:
        _ensure_db_ready()
        if year < 2020 or year > 2050:
            raise HTTPException(status_code=400, detail="Year must be between 2020 and 2050.")
        with db_session(cfg.db_target) as conn:
            conn.execute(
                """
                INSERT INTO nl_tax_rules (
                    year, vat_rate, eb_elec_ex_vat, eb_gas_ex_vat,
                    tax_credit_ex_vat, netbeheer_elec_year_inc_vat, netbeheer_gas_year_inc_vat
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(year) DO UPDATE SET
                    vat_rate = excluded.vat_rate,
                    eb_elec_ex_vat = excluded.eb_elec_ex_vat,
                    eb_gas_ex_vat = excluded.eb_gas_ex_vat,
                    tax_credit_ex_vat = excluded.tax_credit_ex_vat,
                    netbeheer_elec_year_inc_vat = excluded.netbeheer_elec_year_inc_vat,
                    netbeheer_gas_year_inc_vat = excluded.netbeheer_gas_year_inc_vat
                """,
                (
                    year,
                    payload.vat_rate,
                    payload.eb_elec_ex_vat,
                    payload.eb_gas_ex_vat,
                    payload.tax_credit_ex_vat,
                    payload.netbeheer_elec_year_inc_vat,
                    payload.netbeheer_gas_year_inc_vat,
                ),
            )
            saved = dict(
                conn.execute("SELECT * FROM nl_tax_rules WHERE year = ?", (year,)).fetchone()
            )
        return saved

    @app.post("/api/ingest")
    def ingest_p1(payload: IngestPayload) -> dict[str, Any]:
        _ensure_db_ready()
        now = int(time.time())
        closed_params = []
        partial_params = []
        for item in payload.hours:
            h_ts = (int(item.hour_ts) // 3600) * 3600
            tup = (
                h_ts,
                item.elec_t1_kwh,
                item.elec_t2_kwh,
                item.elec_prod_t1_kwh,
                item.elec_prod_t2_kwh,
                item.gas_m3,
                now,
            )
            if item.is_partial == 0:
                closed_params.append(tup)
            else:
                partial_params.append(tup)

        with db_session(cfg.db_target) as conn:
            if closed_params:
                conn.executemany(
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
                    closed_params,
                )
            if partial_params:
                conn.executemany(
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
                    partial_params,
                )
            if payload.live is not None:
                set_meta(conn, "pushed_live_p1", json.dumps(payload.live))
            if payload.ha_backups is not None:
                set_meta(conn, "pushed_ha_backups", json.dumps(payload.ha_backups))
            set_meta(conn, "last_ha_sync_ts", str(now))
            set_meta(conn, "last_ha_sync_error", "")
            total_hours = int(conn.execute("SELECT COUNT(*) FROM hourly_usage").fetchone()[0])

        price_res = None
        if enable_lazy_sync and (payload.live is not None or not cfg.ha_db_path.exists()):
            # Refresh spot prices during push batches so no background timer keeps Railway awake.
            if cfg.is_postgres:
                price_res = _maybe_sync_prices(max_age_sec=3600)
        return {"upserted": len(payload.hours), "total_hours": total_hours, "price_sync": price_res}

    @app.post("/api/sync")
    def trigger_sync() -> dict[str, Any]:
        _ensure_db_ready()
        ha_res: dict[str, Any]
        if cfg.ha_db_path.exists() and not cfg.is_postgres:
            ha_res = sync_from_home_assistant(cfg.ha_db_path, cfg.db_path)
        else:
            with db_session(cfg.db_target) as conn:
                total = int(conn.execute("SELECT COUNT(*) FROM hourly_usage").fetchone()[0])
            ha_res = {"mode": "push_agent", "total_hours": total}
        price_res = sync_spot_prices(cfg.db_target, cfg.backfill_start_iso)
        return {"ha_sync": ha_res, "price_sync": price_res}

    @app.get("/api/backups")
    def backups_status() -> dict[str, Any]:
        _ensure_db_ready()
        info = list_backups(
            backups_dir=cfg.backups_dir,
            backup_mirror_dir=cfg.backup_mirror_dir,
            ha_backups_dir=cfg.ha_backups_dir,
            offsite_backup_dir=cfg.offsite_backup_dir,
        )
        with db_session(cfg.db_target) as conn:
            meta = get_all_meta(conn)
            row_counts = {
                "hourly_usage": int(
                    conn.execute("SELECT COUNT(*) FROM hourly_usage").fetchone()[0]
                ),
                "spot_prices": int(
                    conn.execute("SELECT COUNT(*) FROM spot_prices").fetchone()[0]
                ),
                "contracts": int(
                    conn.execute("SELECT COUNT(*) FROM contracts").fetchone()[0]
                ),
            }
        cloud_mode = not cfg.ha_db_path.exists()
        info["cloud_mode"] = cloud_mode
        info["db_engine"] = "PostgreSQL" if cfg.is_postgres else "SQLite"
        info["row_counts"] = row_counts
        if cfg.ha_backups_dir.exists():
            info["home_assistant_backups"] = inspect_ha_backups(cfg.ha_backups_dir)
        elif meta.get("pushed_ha_backups"):
            try:
                info["home_assistant_backups"] = json.loads(meta["pushed_ha_backups"])
            except json.JSONDecodeError:
                pass
        info["pi_offsite_mirror"] = {
            "last_pull_ts": (int(meta["last_pi_pull_ts"]) if meta.get("last_pi_pull_ts") else None),
            "archive_name": meta.get("last_pi_pull_archive") or None,
            "sha256": meta.get("last_pi_pull_sha256") or None,
        }
        info["timer"] = (
            {"active": False, "state": "cloud", "next_run": None}
            if cloud_mode
            else _get_timer_status()
        )
        return info

    @app.post("/api/backups/run")
    def run_backup_now() -> dict[str, Any]:
        _ensure_db_ready()
        return create_backup(
            db_target=cfg.db_target,
            backups_dir=cfg.backups_dir,
            backup_mirror_dir=cfg.backup_mirror_dir,
            offsite_backup_dir=cfg.offsite_backup_dir,
            reason="manual",
        )

    @app.post("/api/backups/ack-pull")
    def ack_backup_pull(payload: AckPullPayload) -> dict[str, Any]:
        _ensure_db_ready()
        now = int(time.time())
        with db_session(cfg.db_target) as conn:
            set_meta(conn, "last_pi_pull_ts", str(now))
            set_meta(conn, "last_pi_pull_archive", payload.archive_name)
            set_meta(conn, "last_pi_pull_sha256", payload.sha256)
        return {"status": "recorded", "last_pull_ts": now}

    @app.get("/api/backups/download/{filename}")
    def download_backup(filename: str) -> FileResponse:
        _ensure_db_ready()
        if filename == "latest":
            manifest = create_backup(
                db_target=cfg.db_target,
                backups_dir=cfg.backups_dir,
                backup_mirror_dir=cfg.backup_mirror_dir,
                offsite_backup_dir=cfg.offsite_backup_dir,
                reason="download",
            )
            path = resolve_backup_path(cfg.backups_dir, manifest["archive_name"])
            return FileResponse(path, media_type="application/gzip", filename=path.name)
        try:
            path = resolve_backup_path(cfg.backups_dir, filename)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError:
            manifest = create_backup(
                db_target=cfg.db_target,
                backups_dir=cfg.backups_dir,
                backup_mirror_dir=cfg.backup_mirror_dir,
                offsite_backup_dir=cfg.offsite_backup_dir,
                reason="download-regen",
            )
            path = resolve_backup_path(cfg.backups_dir, manifest["archive_name"])
        return FileResponse(path, media_type="application/gzip", filename=path.name)

    @app.get("/api/backups/export-contracts")
    def export_contracts_json() -> Response:
        _ensure_db_ready()
        with db_session(cfg.db_target) as conn:
            contracts = fetch_contracts(conn)
            taxes = list(fetch_tax_rules(conn).values())
        payload = json.dumps(
            {
                "exported_at": datetime.now(AMSTERDAM_TZ).isoformat(),
                "contracts": contracts,
                "nl_tax_rules": taxes,
            },
            indent=2,
        )
        return Response(
            content=payload,
            media_type="application/json",
            headers={
                "Content-Disposition": 'attachment; filename="p1-energy-contracts-taxes.json"'
            },
        )

    @app.post("/api/backups/restore")
    async def restore_backup(request: Request) -> JSONResponse:
        _ensure_db_ready()
        raw = await request.body()
        if not raw:
            raise HTTPException(status_code=400, detail="Empty upload body.")
        try:
            result = restore_backup_bytes(
                raw_bytes=raw,
                db_target=cfg.db_target,
                backups_dir=cfg.backups_dir,
                backup_mirror_dir=cfg.backup_mirror_dir,
                offsite_backup_dir=cfg.offsite_backup_dir,
            )
            return JSONResponse(result)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/export/csv")
    def export_csv(
        granularity: str = Query(default="monthly"),
        scope: str = Query(default="both"),
        bill_mode: str = Query(default="supplier"),
        compare_id: int | None = Query(default=None),
    ) -> Response:
        _ensure_db_ready()
        buf = io.StringIO()
        writer = csv.writer(buf)
        if granularity == "hourly":
            rows = _load_joined_usage(cfg)
            writer.writerow(
                [
                    "hour_ts",
                    "amsterdam_datetime",
                    "elec_t1_kwh",
                    "elec_t2_kwh",
                    "elec_prod_t1_kwh",
                    "elec_prod_t2_kwh",
                    "gas_m3",
                    "elec_spot_ex_vat",
                    "gas_spot_ex_vat",
                ]
            )
            for r in rows:
                dt_str = datetime.fromtimestamp(int(r["hour_ts"]), tz=AMSTERDAM_TZ).isoformat()
                writer.writerow(
                    [
                        r["hour_ts"],
                        dt_str,
                        r["elec_t1_kwh"],
                        r["elec_t2_kwh"],
                        r["elec_prod_t1_kwh"],
                        r["elec_prod_t2_kwh"],
                        r["gas_m3"],
                        r["elec_spot_ex_vat"],
                        r["gas_spot_ex_vat"],
                    ]
                )
            fname = "p1-energy-hourly.csv"
        else:
            joined = _load_joined_usage(cfg)
            with db_session(cfg.db_target) as conn:
                contracts = fetch_contracts(conn)
                tax_rules = fetch_tax_rules(conn)
            ov = compute_overview(
                joined_rows=joined,
                contracts=contracts,
                tax_rules=tax_rules,
                granularity=(
                    granularity if granularity in ("daily", "monthly", "yearly") else "monthly"
                ),
                scope=scope if scope in ("elec", "both", "gas") else "both",
                bill_mode=bill_mode if bill_mode in ("supplier", "full_bill") else "supplier",
                compare_id=compare_id,
            )
            writer.writerow(
                [
                    "period",
                    "days",
                    "elec_t1_kwh",
                    "elec_t2_kwh",
                    "elec_total_kwh",
                    "gas_m3",
                    "active_cost_eur",
                    "comparison_cost_eur",
                    "diff_eur",
                    "diff_pct",
                    "active_avg_unit",
                    "comparison_avg_unit",
                    "breakeven_fixed_kwh",
                ]
            )
            for b in ov["series"]:
                writer.writerow(
                    [
                        b["label"],
                        b["days"],
                        b["elec_t1_kwh"],
                        b["elec_t2_kwh"],
                        b["elec_total_kwh"],
                        b["gas_m3"],
                        b["active_cost"],
                        b["comp_cost"],
                        b["diff"],
                        b["diff_pct"],
                        b["active_avg_unit"],
                        b["comp_avg_unit"],
                        b["breakeven_fixed_kwh"],
                    ]
                )
            fname = f"p1-energy-{granularity}.csv"

        return Response(
            content=buf.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    if cfg.static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(cfg.static_dir)), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(cfg.static_dir / "index.html")

    return app


app = create_app(enable_background_sync=False)
