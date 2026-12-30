"""Tests for Dutch dynamic vs fixed contract pricing engine, DST, and 2026/2027 tax rules."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from p1_energy.db import DEFAULT_CONTRACTS, DEFAULT_NL_TAX_RULES
from p1_energy.pricing_engine import compute_overview, compute_spot_forecast

AMS = ZoneInfo("Europe/Amsterdam")


def _tax_map() -> dict[int, dict[str, float]]:
    out = {}
    for row in DEFAULT_NL_TAX_RULES:
        yr, vat, ebe, ebg, cred, ne, ng = row
        out[yr] = {
            "year": yr,
            "vat_rate": vat,
            "eb_elec_ex_vat": ebe,
            "eb_gas_ex_vat": ebg,
            "tax_credit_ex_vat": cred,
            "netbeheer_elec_year_inc_vat": ne,
            "netbeheer_gas_year_inc_vat": ng,
        }
    return out


def _contracts() -> list[dict]:
    items = []
    for idx, c in enumerate(DEFAULT_CONTRACTS, start=1):
        items.append({"id": idx, **c})
    return items


def test_2026_to_2027_tax_transition() -> None:
    # 2026-12-31 23:00 CET and 2027-01-01 00:00 CET
    ts_2026 = int(datetime(2026, 12, 31, 23, 0, tzinfo=AMS).timestamp())
    ts_2027 = int(datetime(2027, 1, 1, 0, 0, tzinfo=AMS).timestamp())
    rows = [
        {
            "hour_ts": ts_2026,
            "elec_t1_kwh": 100.0,
            "elec_t2_kwh": 0.0,
            "elec_prod_t1_kwh": 0.0,
            "elec_prod_t2_kwh": 0.0,
            "gas_m3": 10.0,
            "elec_spot_ex_vat": 0.10,
            "gas_spot_ex_vat": 0.50,
        },
        {
            "hour_ts": ts_2027,
            "elec_t1_kwh": 100.0,
            "elec_t2_kwh": 0.0,
            "elec_prod_t1_kwh": 0.0,
            "elec_prod_t2_kwh": 0.0,
            "gas_m3": 10.0,
            "elec_spot_ex_vat": 0.10,
            "gas_spot_ex_vat": 0.50,
        },
    ]
    res = compute_overview(
        rows, _contracts(), _tax_map(), granularity="yearly", scope="both", today=date(2027, 1, 1)
    )
    by_yr = {b["label"]: b for b in res["series"]}
    assert set(by_yr.keys()) == {"2026", "2027"}
    # Electricity EB drops from 0.09161*1.21 to 0.08802*1.21
    assert by_yr["2027"]["breakdown"]["elec_eb"] < by_yr["2026"]["breakdown"]["elec_eb"]
    # Gas EB rises from 0.60066*1.21 to 0.61628*1.21
    assert by_yr["2027"]["breakdown"]["gas_eb"] > by_yr["2026"]["breakdown"]["gas_eb"]


def test_dst_spring_and_autumn_hour_counts() -> None:
    # Spring forward: 2026-03-29 has 23 local hours.
    spring_start = int(datetime(2026, 3, 29, 0, 0, tzinfo=AMS).timestamp())
    spring_end = int(datetime(2026, 3, 30, 0, 0, tzinfo=AMS).timestamp())
    # Fall back: 2026-10-25 has 25 local hours.
    fall_start = int(datetime(2026, 10, 25, 0, 0, tzinfo=AMS).timestamp())
    fall_end = int(datetime(2026, 10, 26, 0, 0, tzinfo=AMS).timestamp())

    rows = []
    for ts in list(range(spring_start, spring_end, 3600)) + list(range(fall_start, fall_end, 3600)):
        rows.append(
            {
                "hour_ts": ts,
                "elec_t1_kwh": 0.5,
                "elec_t2_kwh": 0.5,
                "elec_prod_t1_kwh": 0.0,
                "elec_prod_t2_kwh": 0.0,
                "gas_m3": 0.1,
                "elec_spot_ex_vat": 0.08,
                "gas_spot_ex_vat": 0.40,
            }
        )
    res = compute_overview(
        rows, _contracts(), _tax_map(), granularity="daily", scope="elec", today=date(2026, 10, 26)
    )
    by_day = {b["label"]: b for b in res["series"]}
    assert by_day["2026-03-29"]["hours"] == 23
    assert by_day["2026-10-25"]["hours"] == 25


def test_negative_spot_bonus_and_breakeven() -> None:
    contracts = _contracts()
    # Set a €365 welcome bonus on comparison fixed contract (id=2, 365-day term) -> €1/day.
    contracts[1]["start_date"] = "2026-06-01"
    contracts[1]["end_date"] = "2027-05-31"
    contracts[1]["welcome_bonus_inc_vat"] = 365.0
    contracts[1]["monthly_fee_elec_inc_vat"] = 0.0

    ts = int(datetime(2026, 6, 15, 13, 0, tzinfo=AMS).timestamp())
    rows = [
        {
            "hour_ts": ts,
            "elec_t1_kwh": 4.0,
            "elec_t2_kwh": 6.0,
            "elec_prod_t1_kwh": 0.0,
            "elec_prod_t2_kwh": 0.0,
            "gas_m3": 0.0,
            "elec_spot_ex_vat": -0.10,  # Negative spot price!
            "gas_spot_ex_vat": 0.35,
        }
    ]
    res = compute_overview(
        rows,
        contracts,
        _tax_map(),
        granularity="daily",
        scope="elec",
        bill_mode="supplier",
        compare_id=2,
        today=date(2026, 6, 15),
    )
    s = res["summary"]
    assert s["breakdown"]["elec_spot_or_supply"] < 0
    # Verify break-even tariff makes comparison fixed total equal active total.
    be = s["breakeven_fixed_kwh"]
    assert be is not None
    comp_recalc = 10.0 * be - 1.0  # €1/day bonus amortized
    assert abs(comp_recalc - s["active_cost"]) < 0.02


def test_spot_forecast_cheapest_windows() -> None:
    base = datetime(2026, 12, 30, 0, 0, tzinfo=AMS).astimezone(UTC)
    spot_vals = [0.20] * 12 + [
        0.05,
        0.01,
        0.02,
        0.04,
        0.15,
        0.30,
        0.25,
        0.22,
        0.18,
        0.14,
        0.10,
        0.08,
    ]
    rows = [
        {"hour_ts": int(base.timestamp()) + i * 3600, "elec_spot_ex_vat": p, "gas_spot_ex_vat": 0.5}
        for i, p in enumerate(spot_vals)
    ]
    now_ts = int(base.timestamp()) + 10 * 3600
    fc = compute_spot_forecast(rows, _contracts(), _tax_map(), now_ts=now_ts)
    assert fc["best_window_2h"] is not None
    assert fc["best_window_3h"] is not None
    assert fc["best_window_2h"]["start_label"].endswith("13:00")
    assert fc["best_window_3h"]["start_label"].endswith("13:00")
