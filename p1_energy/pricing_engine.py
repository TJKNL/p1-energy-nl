"""Dutch dynamic vs fixed contract pricing, timeline, break-even, and forecast engine."""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

AMSTERDAM_TZ = ZoneInfo("Europe/Amsterdam")


def _days_in_year(year: int) -> int:
    return 366 if calendar.isleap(year) else 365


def _contract_term_days(contract: dict[str, Any], year: int) -> int:
    start_s = contract.get("start_date")
    end_s = contract.get("end_date")
    if start_s and end_s:
        try:
            d0 = date.fromisoformat(start_s)
            d1 = date.fromisoformat(end_s)
            if d1 >= d0:
                return (d1 - d0).days + 1
        except ValueError:
            pass
    return _days_in_year(year)


def _tax_for_year(tax_rules: dict[int, dict[str, Any]], year: int) -> dict[str, Any]:
    if year in tax_rules:
        return tax_rules[year]
    if not tax_rules:
        return {
            "year": year,
            "vat_rate": 0.21,
            "eb_elec_ex_vat": 0.09161,
            "eb_gas_ex_vat": 0.60066,
            "tax_credit_ex_vat": 519.80,
            "netbeheer_elec_year_inc_vat": 495.0,
            "netbeheer_gas_year_inc_vat": 260.0,
        }
    years = sorted(tax_rules.keys())
    if year < years[0]:
        return tax_rules[years[0]]
    return tax_rules[years[-1]]


def resolve_active_contract(contracts: list[dict[str, Any]], date_str: str) -> dict[str, Any]:
    active = [c for c in contracts if c.get("role") == "active"]
    if not active:
        if contracts:
            return contracts[0]
        raise ValueError("No contracts configured in database.")

    matching = [
        c
        for c in active
        if c["start_date"] <= date_str and (not c.get("end_date") or date_str <= c["end_date"])
    ]
    if matching:
        matching.sort(key=lambda c: (c["start_date"], c.get("id", 0)), reverse=True)
        return matching[0]

    # Fallback: nearest active contract if date precedes all configured start dates.
    active.sort(key=lambda c: c["start_date"])
    if date_str < active[0]["start_date"]:
        return active[0]
    return active[-1]


def resolve_comparison_contract(
    contracts: list[dict[str, Any]], compare_id: int | None
) -> dict[str, Any]:
    if compare_id is not None:
        for c in contracts:
            if int(c["id"]) == int(compare_id):
                return c
    for c in contracts:
        if c.get("is_default_comparison"):
            return c
    comparisons = [c for c in contracts if c.get("role") == "comparison"]
    if comparisons:
        return comparisons[0]
    return contracts[0]


def contract_period_status(contract: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    now_d = today or datetime.now(AMSTERDAM_TZ).date()
    start_d = date.fromisoformat(contract["start_date"])
    end_s = contract.get("end_date")
    notice_days = int(contract.get("notice_days") or 30)

    if end_s:
        end_d = date.fromisoformat(end_s)
        total_days = max(1, (end_d - start_d).days + 1)
        elapsed_days = max(0, min(total_days, (now_d - start_d).days + 1))
        days_left = (end_d - now_d).days
        notice_deadline = (end_d - timedelta(days=notice_days)).isoformat()
        progress_pct = round(elapsed_days / total_days * 100.0, 1)
        if days_left < 0:
            state = "expired"
        elif days_left <= 45:
            state = "expiring_soon"
        else:
            state = "active"
    else:
        total_days = None
        elapsed_days = max(0, (now_d - start_d).days + 1)
        days_left = None
        notice_deadline = None
        progress_pct = None
        state = "open_ended"

    return {
        "id": contract.get("id"),
        "name": contract["name"],
        "supplier": contract["supplier"],
        "contract_type": contract["contract_type"],
        "start_date": contract["start_date"],
        "end_date": end_s,
        "notice_days": notice_days,
        "notice_deadline": notice_deadline,
        "elapsed_days": elapsed_days,
        "total_days": total_days,
        "days_left": days_left,
        "progress_pct": progress_pct,
        "status": state,
        "dynamic_markup_elec_inc_vat": contract.get("dynamic_markup_elec_inc_vat", 0.0),
        "dynamic_markup_gas_inc_vat": contract.get("dynamic_markup_gas_inc_vat", 0.0),
        "monthly_fee_elec_inc_vat": contract.get("monthly_fee_elec_inc_vat", 0.0),
        "monthly_fee_gas_inc_vat": contract.get("monthly_fee_gas_inc_vat", 0.0),
    }


def _evaluate_hour_costs(
    row: dict[str, Any],
    contract: dict[str, Any],
    tax: dict[str, Any],
    fallback_elec_spot: float,
    fallback_gas_spot: float,
) -> dict[str, float]:
    vat_mult = 1.0 + float(tax["vat_rate"])
    eb_elec_inc = float(tax["eb_elec_ex_vat"]) * vat_mult
    eb_gas_inc = float(tax["eb_gas_ex_vat"]) * vat_mult

    t1 = float(row.get("elec_t1_kwh") or 0.0)
    t2 = float(row.get("elec_t2_kwh") or 0.0)
    p1 = float(row.get("elec_prod_t1_kwh") or 0.0)
    p2 = float(row.get("elec_prod_t2_kwh") or 0.0)
    gas = float(row.get("gas_m3") or 0.0)

    e_cons = t1 + t2
    e_prod = p1 + p2
    est_elec = 0.0
    est_gas = 0.0

    if contract["contract_type"] == "dynamic":
        raw_es = row.get("elec_spot_ex_vat")
        if raw_es is None:
            es = fallback_elec_spot
            if e_cons > 0 or e_prod > 0:
                est_elec = 1.0
        else:
            es = float(raw_es)
        raw_gs = row.get("gas_spot_ex_vat")
        if raw_gs is None:
            gs = fallback_gas_spot
            if gas > 0:
                est_gas = 1.0
        else:
            gs = float(raw_gs)

        spot_elec_inc = es * vat_mult
        markup_elec = float(contract.get("dynamic_markup_elec_inc_vat") or 0.0)
        elec_unit_inc = spot_elec_inc + markup_elec + eb_elec_inc
        elec_var = e_cons * elec_unit_inc - e_prod * spot_elec_inc

        spot_gas_inc = gs * vat_mult
        markup_gas = float(contract.get("dynamic_markup_gas_inc_vat") or 0.0)
        gas_unit_inc = spot_gas_inc + markup_gas + eb_gas_inc
        gas_var = gas * gas_unit_inc

        return {
            "elec_var": elec_var,
            "elec_spot_cost": e_cons * spot_elec_inc - e_prod * spot_elec_inc,
            "elec_markup_cost": e_cons * markup_elec,
            "elec_eb_cost": e_cons * eb_elec_inc,
            "elec_unit_inc": elec_unit_inc,
            "gas_var": gas_var,
            "gas_spot_cost": gas * spot_gas_inc,
            "gas_markup_cost": gas * markup_gas,
            "gas_eb_cost": gas * eb_gas_inc,
            "gas_unit_inc": gas_unit_inc,
            "est_elec": est_elec,
            "est_gas": est_gas,
        }

    rates_inc_eb = bool(contract.get("rates_include_eb", 1))
    add_eb_e = 0.0 if rates_inc_eb else eb_elec_inc
    add_eb_g = 0.0 if rates_inc_eb else eb_gas_inc
    r_t1 = float(contract.get("fixed_rate_t1_inc_vat") or 0.0) + add_eb_e
    r_t2 = float(contract.get("fixed_rate_t2_inc_vat") or 0.0) + add_eb_e
    r_feedin = float(contract.get("fixed_feedin_rate_inc_vat") or 0.0)
    r_gas = float(contract.get("fixed_gas_rate_inc_vat") or 0.0) + add_eb_g

    elec_var = t1 * r_t1 + t2 * r_t2 - e_prod * r_feedin
    gas_var = gas * r_gas
    elec_unit_eff = (elec_var / e_cons) if e_cons > 0 else (r_t1 + r_t2) / 2.0

    # Decompose fixed supply vs EB for transparency in the Dutch bill breakdown.
    elec_eb_part = min(e_cons * eb_elec_inc, max(0.0, elec_var))
    elec_supply_part = elec_var - elec_eb_part
    gas_eb_part = min(gas * eb_gas_inc, max(0.0, gas_var))
    gas_supply_part = gas_var - gas_eb_part

    return {
        "elec_var": elec_var,
        "elec_spot_cost": elec_supply_part,
        "elec_markup_cost": 0.0,
        "elec_eb_cost": elec_eb_part,
        "elec_unit_inc": elec_unit_eff,
        "gas_var": gas_var,
        "gas_spot_cost": gas_supply_part,
        "gas_markup_cost": 0.0,
        "gas_eb_cost": gas_eb_part,
        "gas_unit_inc": r_gas,
        "est_elec": 0.0,
        "est_gas": 0.0,
    }


def _evaluate_day_fixed(
    contract: dict[str, Any], tax: dict[str, Any], year: int
) -> dict[str, float]:
    days_yr = _days_in_year(year)
    term_days = _contract_term_days(contract, year)
    vat_mult = 1.0 + float(tax["vat_rate"])

    elec_fee = float(contract.get("monthly_fee_elec_inc_vat") or 0.0) * 12.0 / days_yr
    gas_fee = float(contract.get("monthly_fee_gas_inc_vat") or 0.0) * 12.0 / days_yr
    bonus_total = float(contract.get("welcome_bonus_inc_vat") or 0.0)
    bonus_day = bonus_total / term_days if bonus_total > 0 else 0.0

    tax_credit = -(float(tax["tax_credit_ex_vat"]) * vat_mult) / days_yr
    net_elec = float(tax["netbeheer_elec_year_inc_vat"]) / days_yr
    net_gas = float(tax["netbeheer_gas_year_inc_vat"]) / days_yr

    return {
        "elec_fixed_fee": elec_fee,
        "gas_fixed_fee": gas_fee,
        "elec_bonus": bonus_day,
        "tax_credit": tax_credit,
        "netbeheer_elec": net_elec,
        "netbeheer_gas": net_gas,
    }


def _build_daily_spot_fallbacks(
    rows: list[dict[str, Any]],
) -> tuple[dict[str, float], dict[str, float], float, float]:
    by_day_e: dict[str, list[float]] = defaultdict(list)
    by_day_g: dict[str, list[float]] = defaultdict(list)
    all_e: list[float] = []
    all_g: list[float] = []
    for r in rows:
        local_d = datetime.fromtimestamp(int(r["hour_ts"]), tz=AMSTERDAM_TZ).strftime("%Y-%m-%d")
        if r.get("elec_spot_ex_vat") is not None:
            val = float(r["elec_spot_ex_vat"])
            by_day_e[local_d].append(val)
            all_e.append(val)
        if r.get("gas_spot_ex_vat") is not None:
            val = float(r["gas_spot_ex_vat"])
            by_day_g[local_d].append(val)
            all_g.append(val)

    avg_e_global = sum(all_e) / len(all_e) if all_e else 0.08
    avg_g_global = sum(all_g) / len(all_g) if all_g else 0.35
    day_e = {d: sum(v) / len(v) for d, v in by_day_e.items()}
    day_g = {d: sum(v) / len(v) for d, v in by_day_g.items()}
    return day_e, day_g, avg_e_global, avg_g_global


def _empty_acc(label: str) -> dict[str, Any]:
    return {
        "label": label,
        "days": 0,
        "hours": 0,
        "elec_t1_kwh": 0.0,
        "elec_t2_kwh": 0.0,
        "elec_prod_kwh": 0.0,
        "elec_total_kwh": 0.0,
        "gas_m3": 0.0,
        "estimated_spot_hours": 0,
        # Active contract totals
        "active_elec_var": 0.0,
        "active_elec_spot": 0.0,
        "active_elec_markup": 0.0,
        "active_elec_eb": 0.0,
        "active_elec_fixed_fee": 0.0,
        "active_elec_bonus": 0.0,
        "active_gas_var": 0.0,
        "active_gas_spot": 0.0,
        "active_gas_markup": 0.0,
        "active_gas_eb": 0.0,
        "active_gas_fixed_fee": 0.0,
        # Comparison contract totals
        "comp_elec_var": 0.0,
        "comp_elec_fixed_fee": 0.0,
        "comp_elec_bonus": 0.0,
        "comp_gas_var": 0.0,
        "comp_gas_fixed_fee": 0.0,
        # Regulated items
        "netbeheer_elec": 0.0,
        "netbeheer_gas": 0.0,
        "tax_credit": 0.0,
        "vat_rate": 0.21,
    }


def _finalize_bucket(acc: dict[str, Any], scope: str, bill_mode: str) -> dict[str, Any]:
    active_elec_supplier = (
        acc["active_elec_var"] + acc["active_elec_fixed_fee"] - acc["active_elec_bonus"]
    )
    active_gas_supplier = acc["active_gas_var"] + acc["active_gas_fixed_fee"]
    comp_elec_supplier = acc["comp_elec_var"] + acc["comp_elec_fixed_fee"] - acc["comp_elec_bonus"]
    comp_gas_supplier = acc["comp_gas_var"] + acc["comp_gas_fixed_fee"]

    include_reg = bill_mode == "full_bill"
    reg_elec = (acc["netbeheer_elec"] + acc["tax_credit"]) if include_reg else 0.0
    reg_gas = acc["netbeheer_gas"] if include_reg else 0.0

    if scope == "elec":
        active_cost = active_elec_supplier + reg_elec
        comp_cost = comp_elec_supplier + reg_elec
    elif scope == "gas":
        active_cost = active_gas_supplier + reg_gas
        comp_cost = comp_gas_supplier + reg_gas
    else:
        active_cost = active_elec_supplier + active_gas_supplier + reg_elec + reg_gas
        comp_cost = comp_elec_supplier + comp_gas_supplier + reg_elec + reg_gas

    # Savings > 0 means Active (currently Dynamic) is cheaper than Comparison (Fixed).
    diff = comp_cost - active_cost
    diff_pct = (diff / comp_cost * 100.0) if abs(comp_cost) > 1e-6 else 0.0

    e_kwh = acc["elec_total_kwh"]
    gas_m3 = acc["gas_m3"]
    if scope == "gas":
        active_avg_unit = (active_cost / gas_m3) if gas_m3 > 0 else 0.0
        comp_avg_unit = (comp_cost / gas_m3) if gas_m3 > 0 else 0.0
    else:
        active_avg_unit = (active_elec_supplier / e_kwh) if e_kwh > 0 else 0.0
        comp_avg_unit = (comp_elec_supplier / e_kwh) if e_kwh > 0 else 0.0

    comp_net_elec_fixed = acc["comp_elec_fixed_fee"] - acc["comp_elec_bonus"]
    breakeven_fixed_kwh = (
        ((active_elec_supplier - comp_net_elec_fixed) / e_kwh) if e_kwh > 0 else None
    )

    vat_rate = acc["vat_rate"]
    vat_portion = active_cost * (vat_rate / (1.0 + vat_rate)) if active_cost > 0 else 0.0

    return {
        "label": acc["label"],
        "days": acc["days"],
        "hours": acc["hours"],
        "elec_t1_kwh": round(acc["elec_t1_kwh"], 2),
        "elec_t2_kwh": round(acc["elec_t2_kwh"], 2),
        "elec_prod_kwh": round(acc["elec_prod_kwh"], 2),
        "elec_total_kwh": round(e_kwh, 2),
        "gas_m3": round(gas_m3, 2),
        "active_cost": round(active_cost, 2),
        "comp_cost": round(comp_cost, 2),
        "diff": round(diff, 2),
        "diff_pct": round(diff_pct, 1),
        "active_avg_unit": round(active_avg_unit, 4),
        "comp_avg_unit": round(comp_avg_unit, 4),
        "breakeven_fixed_kwh": round(breakeven_fixed_kwh, 4)
        if breakeven_fixed_kwh is not None
        else None,
        "estimated_spot_hours": acc["estimated_spot_hours"],
        "breakdown": {
            "elec_spot_or_supply": round(acc["active_elec_spot"], 2),
            "elec_markup": round(acc["active_elec_markup"], 2),
            "elec_eb": round(acc["active_elec_eb"], 2),
            "elec_fixed_fee": round(acc["active_elec_fixed_fee"], 2),
            "elec_bonus": round(-acc["active_elec_bonus"], 2),
            "gas_spot_or_supply": round(acc["active_gas_spot"], 2),
            "gas_markup": round(acc["active_gas_markup"], 2),
            "gas_eb": round(acc["active_gas_eb"], 2),
            "gas_fixed_fee": round(acc["active_gas_fixed_fee"], 2),
            "netbeheer_elec": round(acc["netbeheer_elec"], 2),
            "netbeheer_gas": round(acc["netbeheer_gas"], 2),
            "tax_credit": round(acc["tax_credit"], 2),
            "vat_included_share": round(vat_portion, 2),
            "active_elec_supplier_total": round(active_elec_supplier, 2),
            "active_gas_supplier_total": round(active_gas_supplier, 2),
            "comp_elec_supplier_total": round(comp_elec_supplier, 2),
            "comp_gas_supplier_total": round(comp_gas_supplier, 2),
        },
    }


def _merge_acc(dst: dict[str, Any], src: dict[str, Any]) -> None:
    dst["days"] += src["days"]
    dst["hours"] += src["hours"]
    dst["estimated_spot_hours"] += src["estimated_spot_hours"]
    for key in (
        "elec_t1_kwh",
        "elec_t2_kwh",
        "elec_prod_kwh",
        "elec_total_kwh",
        "gas_m3",
        "active_elec_var",
        "active_elec_spot",
        "active_elec_markup",
        "active_elec_eb",
        "active_elec_fixed_fee",
        "active_elec_bonus",
        "active_gas_var",
        "active_gas_spot",
        "active_gas_markup",
        "active_gas_eb",
        "active_gas_fixed_fee",
        "comp_elec_var",
        "comp_elec_fixed_fee",
        "comp_elec_bonus",
        "comp_gas_var",
        "comp_gas_fixed_fee",
        "netbeheer_elec",
        "netbeheer_gas",
        "tax_credit",
    ):
        dst[key] += src[key]
    dst["vat_rate"] = src["vat_rate"]


def compute_overview(
    joined_rows: list[dict[str, Any]],
    contracts: list[dict[str, Any]],
    tax_rules: dict[int, dict[str, Any]],
    granularity: str = "monthly",
    scope: str = "elec",
    bill_mode: str = "supplier",
    compare_id: int | None = None,
    month_filter: str | None = None,
    year_filter: int | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    if granularity not in ("daily", "monthly", "yearly"):
        granularity = "monthly"
    if scope not in ("elec", "both", "gas"):
        scope = "elec"
    if bill_mode not in ("supplier", "full_bill"):
        bill_mode = "supplier"

    comp_contract = resolve_comparison_contract(contracts, compare_id)
    today_d = today or datetime.now(AMSTERDAM_TZ).date()
    current_active = resolve_active_contract(contracts, today_d.isoformat())

    day_e_fb, day_g_fb, global_e_fb, global_g_fb = _build_daily_spot_fallbacks(joined_rows)

    # First aggregate per local calendar day so daily fixed fees & DST days are exact.
    daily_accs: dict[str, dict[str, Any]] = {}
    all_months: set[str] = set()
    all_years: set[int] = set()

    for r in joined_rows:
        local_dt = datetime.fromtimestamp(int(r["hour_ts"]), tz=AMSTERDAM_TZ)
        d_str = local_dt.strftime("%Y-%m-%d")
        m_str = local_dt.strftime("%Y-%m")
        yr = local_dt.year
        all_months.add(m_str)
        all_years.add(yr)

        if d_str not in daily_accs:
            daily_accs[d_str] = _empty_acc(d_str)
            daily_accs[d_str]["days"] = 1
            tax = _tax_for_year(tax_rules, yr)
            daily_accs[d_str]["vat_rate"] = float(tax["vat_rate"])
            active_c = resolve_active_contract(contracts, d_str)
            a_fix = _evaluate_day_fixed(active_c, tax, yr)
            c_fix = _evaluate_day_fixed(comp_contract, tax, yr)
            daily_accs[d_str]["active_elec_fixed_fee"] = a_fix["elec_fixed_fee"]
            daily_accs[d_str]["active_elec_bonus"] = a_fix["elec_bonus"]
            daily_accs[d_str]["active_gas_fixed_fee"] = a_fix["gas_fixed_fee"]
            daily_accs[d_str]["comp_elec_fixed_fee"] = c_fix["elec_fixed_fee"]
            daily_accs[d_str]["comp_elec_bonus"] = c_fix["elec_bonus"]
            daily_accs[d_str]["comp_gas_fixed_fee"] = c_fix["gas_fixed_fee"]
            daily_accs[d_str]["netbeheer_elec"] = a_fix["netbeheer_elec"]
            daily_accs[d_str]["netbeheer_gas"] = a_fix["netbeheer_gas"]
            daily_accs[d_str]["tax_credit"] = a_fix["tax_credit"]
        else:
            tax = _tax_for_year(tax_rules, yr)
            active_c = resolve_active_contract(contracts, d_str)

        acc = daily_accs[d_str]
        e_fb = day_e_fb.get(d_str, global_e_fb)
        g_fb = day_g_fb.get(d_str, global_g_fb)
        a_hr = _evaluate_hour_costs(r, active_c, tax, e_fb, g_fb)
        c_hr = _evaluate_hour_costs(r, comp_contract, tax, e_fb, g_fb)

        t1 = float(r.get("elec_t1_kwh") or 0.0)
        t2 = float(r.get("elec_t2_kwh") or 0.0)
        prod = float(r.get("elec_prod_t1_kwh") or 0.0) + float(r.get("elec_prod_t2_kwh") or 0.0)
        gas = float(r.get("gas_m3") or 0.0)

        acc["hours"] += 1
        acc["elec_t1_kwh"] += t1
        acc["elec_t2_kwh"] += t2
        acc["elec_prod_kwh"] += prod
        acc["elec_total_kwh"] += t1 + t2
        acc["gas_m3"] += gas
        acc["estimated_spot_hours"] += int(a_hr["est_elec"] or a_hr["est_gas"] or c_hr["est_elec"])
        acc["active_elec_var"] += a_hr["elec_var"]
        acc["active_elec_spot"] += a_hr["elec_spot_cost"]
        acc["active_elec_markup"] += a_hr["elec_markup_cost"]
        acc["active_elec_eb"] += a_hr["elec_eb_cost"]
        acc["active_gas_var"] += a_hr["gas_var"]
        acc["active_gas_spot"] += a_hr["gas_spot_cost"]
        acc["active_gas_markup"] += a_hr["gas_markup_cost"]
        acc["active_gas_eb"] += a_hr["gas_eb_cost"]
        acc["comp_elec_var"] += c_hr["elec_var"]
        acc["comp_gas_var"] += c_hr["gas_var"]

    sorted_days = sorted(daily_accs.keys())
    if granularity == "daily":
        if month_filter and month_filter != "last30":
            selected_days = [d for d in sorted_days if d.startswith(month_filter)]
        elif year_filter:
            selected_days = [d for d in sorted_days if d.startswith(f"{year_filter}-")]
        else:
            selected_days = sorted_days[-30:]
    elif granularity == "monthly":
        if year_filter:
            selected_days = [d for d in sorted_days if d.startswith(f"{year_filter}-")]
        else:
            selected_days = sorted_days
    else:
        selected_days = sorted_days

    bucket_accs: dict[str, dict[str, Any]] = {}
    total_acc = _empty_acc("total")
    for d_str in selected_days:
        d_acc = daily_accs[d_str]
        _merge_acc(total_acc, d_acc)
        if granularity == "daily":
            key = d_str
        elif granularity == "monthly":
            key = d_str[:7]
        else:
            key = d_str[:4]
        if key not in bucket_accs:
            bucket_accs[key] = _empty_acc(key)
        _merge_acc(bucket_accs[key], d_acc)

    series = [
        _finalize_bucket(bucket_accs[k], scope, bill_mode) for k in sorted(bucket_accs.keys())
    ]
    summary = _finalize_bucket(total_acc, scope, bill_mode)

    # Compute 365-day annualized projection for partial periods/years.
    rec_days = summary["days"]
    annual_projection: dict[str, Any] | None = None
    if rec_days > 0:
        scale = 365.0 / rec_days
        annual_projection = {
            "recorded_days": rec_days,
            "days_in_year": 365,
            "elec_kwh": round(summary["elec_total_kwh"] * scale, 0),
            "gas_m3": round(summary["gas_m3"] * scale, 0),
            "active_annual_eur": round(summary["active_cost"] * scale, 2),
            "comp_annual_eur": round(summary["comp_cost"] * scale, 2),
            "diff_annual_eur": round(summary["diff"] * scale, 2),
            "active_monthly_eur": round(summary["active_cost"] * scale / 12.0, 2),
            "comp_monthly_eur": round(summary["comp_cost"] * scale / 12.0, 2),
        }

    return {
        "granularity": granularity,
        "scope": scope,
        "bill_mode": bill_mode,
        "month_filter": month_filter,
        "year_filter": year_filter,
        "available_months": sorted(all_months, reverse=True),
        "available_years": sorted(all_years, reverse=True),
        "active_contract": contract_period_status(current_active, today_d),
        "comparison_contract": contract_period_status(comp_contract, today_d),
        "summary": summary,
        "annual_projection": annual_projection,
        "series": series,
    }


def compute_day_detail(
    day_rows: list[dict[str, Any]],
    date_str: str,
    contracts: list[dict[str, Any]],
    tax_rules: dict[int, dict[str, Any]],
    compare_id: int | None = None,
    scope: str = "elec",
) -> dict[str, Any]:
    target_d = date.fromisoformat(date_str)
    tax = _tax_for_year(tax_rules, target_d.year)
    active_c = resolve_active_contract(contracts, date_str)
    comp_c = resolve_comparison_contract(contracts, compare_id)
    day_e_fb, day_g_fb, global_e_fb, global_g_fb = _build_daily_spot_fallbacks(day_rows)
    e_fb = day_e_fb.get(date_str, global_e_fb)
    g_fb = day_g_fb.get(date_str, global_g_fb)

    hours_out: list[dict[str, Any]] = []
    for r in sorted(day_rows, key=lambda x: int(x["hour_ts"])):
        local_dt = datetime.fromtimestamp(int(r["hour_ts"]), tz=AMSTERDAM_TZ)
        if local_dt.strftime("%Y-%m-%d") != date_str:
            continue
        a_hr = _evaluate_hour_costs(r, active_c, tax, e_fb, g_fb)
        c_hr = _evaluate_hour_costs(r, comp_c, tax, e_fb, g_fb)
        t1 = float(r.get("elec_t1_kwh") or 0.0)
        t2 = float(r.get("elec_t2_kwh") or 0.0)
        gas = float(r.get("gas_m3") or 0.0)
        if scope == "gas":
            a_cost = a_hr["gas_var"]
            c_cost = c_hr["gas_var"]
        elif scope == "both":
            a_cost = a_hr["elec_var"] + a_hr["gas_var"]
            c_cost = c_hr["elec_var"] + c_hr["gas_var"]
        else:
            a_cost = a_hr["elec_var"]
            c_cost = c_hr["elec_var"]

        hours_out.append(
            {
                "hour_ts": int(r["hour_ts"]),
                "hour_label": local_dt.strftime("%H:%M"),
                "is_partial": bool(r.get("is_partial")),
                "elec_t1_kwh": round(t1, 3),
                "elec_t2_kwh": round(t2, 3),
                "elec_total_kwh": round(t1 + t2, 3),
                "gas_m3": round(gas, 3),
                "spot_ex_vat": (
                    round(float(r["elec_spot_ex_vat"]), 5)
                    if r.get("elec_spot_ex_vat") is not None
                    else None
                ),
                "active_unit_inc": round(
                    a_hr["gas_unit_inc"] if scope == "gas" else a_hr["elec_unit_inc"], 4
                ),
                "comp_unit_inc": round(
                    c_hr["gas_unit_inc"] if scope == "gas" else c_hr["elec_unit_inc"], 4
                ),
                "active_cost": round(a_cost, 4),
                "comp_cost": round(c_cost, 4),
            }
        )

    return {
        "date": date_str,
        "scope": scope,
        "hour_count": len(hours_out),
        "active_contract": active_c["name"],
        "comparison_contract": comp_c["name"],
        "hours": hours_out,
    }


def _find_cheapest_window(
    items: list[dict[str, Any]], start_idx: int, width: int
) -> dict[str, Any] | None:
    if start_idx + width > len(items):
        return None
    best_avg = None
    best_slice = None
    for i in range(start_idx, len(items) - width + 1):
        chunk = items[i : i + width]
        avg_p = sum(x["all_in_inc_vat"] for x in chunk) / width
        if best_avg is None or avg_p < best_avg:
            best_avg = avg_p
            best_slice = chunk
    if best_slice is None or best_avg is None:
        return None
    end_dt = datetime.fromtimestamp(best_slice[-1]["hour_ts"] + 3600, tz=AMSTERDAM_TZ)
    return {
        "hours": width,
        "start_label": f"{best_slice[0]['date']} {best_slice[0]['hour_label']}",
        "end_label": end_dt.strftime("%Y-%m-%d %H:%M"),
        "avg_all_in_inc_vat": round(best_avg, 4),
        "start_hour_ts": best_slice[0]["hour_ts"],
    }


def compute_spot_forecast(
    spot_rows: list[dict[str, Any]],
    contracts: list[dict[str, Any]],
    tax_rules: dict[int, dict[str, Any]],
    now_ts: int | None = None,
) -> dict[str, Any]:
    now_epoch = now_ts if now_ts is not None else int(datetime.now(UTC).timestamp())
    now_local = datetime.fromtimestamp(now_epoch, tz=AMSTERDAM_TZ)
    cur_hour_ts = (now_epoch // 3600) * 3600
    today_d = now_local.date()
    tomorrow_d = today_d + timedelta(days=1)

    active_c = resolve_active_contract(contracts, today_d.isoformat())
    markup = float(active_c.get("dynamic_markup_elec_inc_vat") or 0.0)

    items: list[dict[str, Any]] = []
    for r in sorted(spot_rows, key=lambda x: int(x["hour_ts"])):
        if r.get("elec_spot_ex_vat") is None:
            continue
        local_dt = datetime.fromtimestamp(int(r["hour_ts"]), tz=AMSTERDAM_TZ)
        if local_dt.date() not in (today_d, tomorrow_d):
            continue
        tax = _tax_for_year(tax_rules, local_dt.year)
        vat_mult = 1.0 + float(tax["vat_rate"])
        eb_inc = float(tax["eb_elec_ex_vat"]) * vat_mult
        spot_ex = float(r["elec_spot_ex_vat"])
        spot_inc = spot_ex * vat_mult
        all_in = spot_inc + markup + eb_inc
        items.append(
            {
                "hour_ts": int(r["hour_ts"]),
                "date": local_dt.strftime("%Y-%m-%d"),
                "day_tag": "today" if local_dt.date() == today_d else "tomorrow",
                "hour_label": local_dt.strftime("%H:%M"),
                "is_current": int(r["hour_ts"]) == cur_hour_ts,
                "is_past": int(r["hour_ts"]) < cur_hour_ts,
                "spot_ex_vat": round(spot_ex, 5),
                "spot_inc_vat": round(spot_inc, 4),
                "eb_inc_vat": round(eb_inc, 4),
                "markup_inc_vat": round(markup, 4),
                "all_in_inc_vat": round(all_in, 4),
            }
        )

    all_prices = [x["all_in_inc_vat"] for x in items]
    today_items = [x for x in items if x["day_tag"] == "today"]
    tomorrow_items = [x for x in items if x["day_tag"] == "tomorrow"]

    upcoming_idx = next((i for i, x in enumerate(items) if not x["is_past"]), len(items))
    best_2h = _find_cheapest_window(items, upcoming_idx, 2)
    best_3h = _find_cheapest_window(items, upcoming_idx, 3)

    current_item = next((x for x in items if x["is_current"]), None)
    return {
        "active_contract": active_c["name"],
        "markup_inc_vat": round(markup, 4),
        "today_date": today_d.isoformat(),
        "tomorrow_date": tomorrow_d.isoformat(),
        "has_tomorrow": len(tomorrow_items) > 0,
        "current": current_item,
        "min_all_in": round(min(all_prices), 4) if all_prices else None,
        "max_all_in": round(max(all_prices), 4) if all_prices else None,
        "avg_today_all_in": (
            round(sum(x["all_in_inc_vat"] for x in today_items) / len(today_items), 4)
            if today_items
            else None
        ),
        "avg_tomorrow_all_in": (
            round(sum(x["all_in_inc_vat"] for x in tomorrow_items) / len(tomorrow_items), 4)
            if tomorrow_items
            else None
        ),
        "negative_spot_hours": sum(1 for x in items if x["spot_ex_vat"] < 0),
        "best_window_2h": best_2h,
        "best_window_3h": best_3h,
        "hours": items,
    }


def compute_contract_history(
    joined_rows: list[dict[str, Any]],
    contracts: list[dict[str, Any]],
    tax_rules: dict[int, dict[str, Any]],
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Build chronological history of active contracts with realized usage & cost totals."""
    today_d = today or datetime.now(AMSTERDAM_TZ).date()
    today_str = today_d.isoformat()
    active_list = sorted(
        (c for c in contracts if c.get("role") == "active"),
        key=lambda x: (x["start_date"], int(x.get("id") or 0)),
        reverse=True,
    )
    day_e_fb, day_g_fb, global_e_fb, global_g_fb = _build_daily_spot_fallbacks(joined_rows)

    # Pre-bucket joined rows by local date for fast per-contract aggregation.
    rows_by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in joined_rows:
        d_str = datetime.fromtimestamp(int(r["hour_ts"]), tz=AMSTERDAM_TZ).strftime("%Y-%m-%d")
        rows_by_day[d_str].append(r)

    history: list[dict[str, Any]] = []
    for c in active_list:
        start_s = str(c["start_date"])
        end_s = str(c["end_date"]) if c.get("end_date") else None
        if start_s > today_str:
            timeline_state = "upcoming"
        elif end_s and end_s < today_str:
            timeline_state = "past"
        else:
            timeline_state = "current"

        rec_days = 0
        elec_kwh = 0.0
        gas_m3 = 0.0
        elec_var = 0.0
        gas_var = 0.0
        elec_fixed = 0.0
        gas_fixed = 0.0
        elec_bonus = 0.0

        upper = end_s or "9999-12-31"
        for d_str, d_rows in rows_by_day.items():
            if not (start_s <= d_str <= upper):
                continue
            rec_days += 1
            yr = int(d_str[:4])
            tax = _tax_for_year(tax_rules, yr)
            fx = _evaluate_day_fixed(c, tax, yr)
            elec_fixed += fx["elec_fixed_fee"]
            gas_fixed += fx["gas_fixed_fee"]
            elec_bonus += fx["elec_bonus"]
            e_fb = day_e_fb.get(d_str, global_e_fb)
            g_fb = day_g_fb.get(d_str, global_g_fb)
            for r in d_rows:
                hr = _evaluate_hour_costs(r, c, tax, e_fb, g_fb)
                elec_kwh += float(r.get("elec_t1_kwh") or 0.0) + float(r.get("elec_t2_kwh") or 0.0)
                gas_m3 += float(r.get("gas_m3") or 0.0)
                elec_var += hr["elec_var"]
                gas_var += hr["gas_var"]

        elec_supplier = elec_var + elec_fixed - elec_bonus
        gas_supplier = gas_var + gas_fixed
        history.append(
            {
                "id": c.get("id"),
                "name": c["name"],
                "supplier": c["supplier"],
                "contract_type": c["contract_type"],
                "start_date": start_s,
                "end_date": end_s,
                "timeline_state": timeline_state,
                "period": contract_period_status(c, today_d),
                "dynamic_markup_elec_inc_vat": c.get("dynamic_markup_elec_inc_vat", 0.0),
                "dynamic_markup_gas_inc_vat": c.get("dynamic_markup_gas_inc_vat", 0.0),
                "fixed_rate_t1_inc_vat": c.get("fixed_rate_t1_inc_vat", 0.0),
                "fixed_rate_t2_inc_vat": c.get("fixed_rate_t2_inc_vat", 0.0),
                "fixed_gas_rate_inc_vat": c.get("fixed_gas_rate_inc_vat", 0.0),
                "monthly_fee_elec_inc_vat": c.get("monthly_fee_elec_inc_vat", 0.0),
                "monthly_fee_gas_inc_vat": c.get("monthly_fee_gas_inc_vat", 0.0),
                "stats": {
                    "recorded_days": rec_days,
                    "elec_kwh": round(elec_kwh, 2),
                    "gas_m3": round(gas_m3, 2),
                    "elec_supplier_eur": round(elec_supplier, 2),
                    "gas_supplier_eur": round(gas_supplier, 2),
                    "total_supplier_eur": round(elec_supplier + gas_supplier, 2),
                    "avg_elec_eur_kwh": round(elec_supplier / elec_kwh, 4) if elec_kwh > 0 else 0.0,
                },
            }
        )
    return history
