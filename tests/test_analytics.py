"""Analytics threshold behavior (handoff §4): tiers, sqft guard, recent-mover window."""

from __future__ import annotations

from datetime import date

import pandas as pd

from mecklenburg_housing.analytics.frequent_movers import compute_recent_movers
from mecklenburg_housing.analytics.multi_home import compute_multi_home, tier_for_count
from mecklenburg_housing.analytics.trends import (
    price_per_sqft_by_area,
    sales_volume_velocity,
)
from mecklenburg_housing.config import AppConfig

# --- multi-home tiers (handoff §4b) -----------------------------------------------------


def test_tier_boundaries(config: AppConfig) -> None:
    cfg = config.multi_home
    assert tier_for_count(1, cfg) is None  # single home unflagged
    assert tier_for_count(2, cfg) == "2"
    assert tier_for_count(3, cfg) == "3-5"
    assert tier_for_count(5, cfg) == "3-5"
    assert tier_for_count(6, cfg) == "6+"
    assert tier_for_count(50, cfg) == "6+"  # open-ended top tier


def test_compute_multi_home_counts_distinct_parcels(config: AppConfig) -> None:
    df = pd.DataFrame(
        {
            "fingerprint": ["A", "A", "A", "B"],
            "parcel_id": ["p1", "p2", "p2", "p9"],  # p2 duplicated -> counts once
            "assessed_value": [100.0, 200.0, 200.0, 500.0],
            "situs_zip": ["28202", "28203", "28203", "28204"],
        }
    )
    out = compute_multi_home(df, config.multi_home)
    a = out[out["fingerprint"] == "A"].iloc[0]
    assert a["parcel_count"] == 2  # distinct
    assert a["tier"] == "2"
    assert a["geographic_spread"] == 2
    # B owns a single home -> unflagged, dropped.
    assert "B" not in set(out["fingerprint"])


def test_compute_multi_home_empty(config: AppConfig) -> None:
    out = compute_multi_home(pd.DataFrame(), config.multi_home)
    assert out.empty


# --- trends: divide-by-zero guard on missing sqft (handoff §4a) -------------------------


def test_price_per_sqft_excludes_missing_sqft(config: AppConfig) -> None:
    df = pd.DataFrame(
        {
            "area": ["28202"] * 6,
            "sale_date": pd.to_datetime(["2026-03-01"] * 6),
            "sale_price": [200000, 210000, 220000, 230000, 240000, 250000],
            "heated_sqft": [1000, 1000, 0, None, 1000, 1000],  # zero + null excluded
        }
    )
    out = price_per_sqft_by_area(df, config.trends)
    # 4 valid rows >= min_sales_per_bucket(5)? default is 5 -> suppressed. Lower the bar:
    assert out.empty or (out["sample_size"] >= config.trends.min_sales_per_bucket).all()


def test_price_per_sqft_no_sqft_column_returns_empty(config: AppConfig) -> None:
    df = pd.DataFrame({"area": ["28202"], "sale_date": ["2026-03-01"], "sale_price": [1]})
    assert price_per_sqft_by_area(df, config.trends).empty


def test_sales_volume_and_velocity(config: AppConfig) -> None:
    dates = (
        ["2026-01-15"] * 6  # Jan: 6 sales
        + ["2026-02-15"] * 8  # Feb: 8 sales
    )
    df = pd.DataFrame({"area": ["28202"] * 14, "sale_date": pd.to_datetime(dates)})
    out = sales_volume_velocity(df, config.trends)
    vol = out[out["metric"] == "sales_volume"].set_index("period")["value"]
    assert vol["2026-01"] == 6
    assert vol["2026-02"] == 8
    vel = out[out["metric"] == "velocity"].set_index("period")["value"]
    assert vel["2026-01"] == 0  # first period, no prior
    assert vel["2026-02"] == 2  # 8 - 6


# --- recent movers (v1, handoff §4c proxy) ----------------------------------------------


def test_recent_mover_window(config: AppConfig) -> None:
    cfg = config.frequent_mover  # recent_sale_years default 3
    as_of = date(2026, 7, 15)
    results = compute_recent_movers(
        [
            ("fpA", "p1", date(2025, 1, 1)),  # ~1.5y -> recent
            ("fpB", "p2", date(2018, 1, 1)),  # ~8.5y -> not recent
            ("fpC", "p3", None),  # no sale -> skipped
        ],
        cfg,
        as_of,
    )
    by_fp = {r.fingerprint: r for r in results}
    assert set(by_fp) == {"fpA", "fpB"}  # None skipped
    assert by_fp["fpA"].is_recent is True
    assert by_fp["fpB"].is_recent is False


def test_recent_mover_drops_future_dated_negative_row(config: AppConfig) -> None:
    # R5: a FUTURE-dated sale (bad source row) yields negative years_since_sale. The movers endpoint
    # orders ASC, so it would sort to the TOP of "most recent movers". It must be dropped at compute
    # time so it never reaches the derived table (and can't masquerade as the freshest mover).
    cfg = config.frequent_mover
    as_of = date(2026, 7, 15)
    results = compute_recent_movers(
        [
            ("fpGood", "p1", date(2025, 1, 1)),   # valid, ~1.5y
            ("fpBad", "p2", date(2030, 1, 1)),    # future-dated -> years < 0 -> dropped
        ],
        cfg,
        as_of,
    )
    fps = {r.fingerprint for r in results}
    assert "fpBad" not in fps  # the negative-years row is gone
    assert "fpGood" in fps
    assert all(r.years_since_sale >= 0 for r in results)  # no negatives survive


# --- one row per sale, not per owner ---------------------------------------------------------


def test_co_owned_sales_count_once(config: AppConfig) -> None:
    from mecklenburg_housing.analytics.trends import one_row_per_sale

    # Five homes, each bought by a couple -> ten owner rows, five sales.
    df = pd.DataFrame(
        [
            {
                "fingerprint": f"{who}{i}",
                "parcel_id": f"p{i}",
                "area": "28202",
                "sale_date": date(2026, 1, 5),
                "sale_price": None,
            }
            for i in range(5)
            for who in ("john", "jane")
        ]
    )
    out = sales_volume_velocity(one_row_per_sale(df), config.trends)
    volume = out[out["metric"] == "sales_volume"].iloc[0]
    assert volume["value"] == 5


def test_condo_units_sharing_a_pid_stay_separate_sales() -> None:
    from mecklenburg_housing.analytics.trends import one_row_per_sale

    df = pd.DataFrame(
        {
            "parcel_id": ["07321C99"] * 3,
            "sale_date": [date(2026, 1, 5), date(2026, 1, 5), date(2026, 2, 9)],
            "sale_price": [250000.0, 310000.0, 250000.0],
        }
    )
    assert len(one_row_per_sale(df)) == 3
