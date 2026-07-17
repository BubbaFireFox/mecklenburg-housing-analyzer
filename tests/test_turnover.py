"""Aggregate turnover forecast + tenure histogram (analytics/turnover.py).

These assert the AGGREGATE-ONLY contract: a per-area rate and a per-band count, never anything
keyed to an owner. Pure functions, no DB.
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from mecklenburg_housing.analytics.turnover import (
    compute_turnover_forecast,
    tenure_histogram,
)
from mecklenburg_housing.config import AppConfig, TurnoverConfig


def _cfg(**overrides: object) -> TurnoverConfig:
    base = dict(
        recent_window_years=1.0,
        lookback_years=5.0,
        projection_horizon_months=12,
        smoothing_weight=0.5,
        min_parcels_per_area=3,  # small so the tiny test fixtures aren't all suppressed
        tenure_edges=[1, 3, 5, 10],
    )
    base.update(overrides)
    return TurnoverConfig(**base)  # type: ignore[arg-type]


def test_turnover_rate_and_denominator() -> None:
    as_of = date(2026, 7, 15)
    # ZIP 28203: 4 parcels. p1 sold ~0.5y ago (recent), p2 sold ~4y ago (in lookback, not recent),
    # p3 sold ~9y ago (outside lookback), p4 never sold. Denominator must be all 4 (housing stock).
    df = pd.DataFrame(
        {
            "area": ["28203", "28203", "28203", "28203"],
            "parcel_id": ["p1", "p2", "p3", "p4"],
            "sale_date": [
                date(2026, 1, 10),
                date(2022, 7, 1),
                date(2017, 7, 1),
                None,
            ],
        }
    )
    out = compute_turnover_forecast(df, _cfg(), as_of)
    row = out[out["area"] == "28203"].iloc[0]
    assert row["parcel_base"] == 4  # never-sold parcel counted in the denominator
    # observed = 1 recent sale / 1yr window / 4 parcels = 0.25
    assert row["observed_annual_rate"] == 0.25
    # baseline = 2 sales within 5y (p1, p2) / 5yr / 4 parcels = 0.1
    assert row["baseline_annual_rate"] == 0.1
    # projected = 0.5*0.25 + 0.5*0.1 = 0.175
    assert row["projected_annual_rate"] == 0.175
    # projected_sales = 0.175 * 4 * (12/12) = 0.7
    assert row["projected_sales"] == 0.7


def test_turnover_suppresses_small_areas() -> None:
    as_of = date(2026, 7, 15)
    df = pd.DataFrame(
        {
            "area": ["28203", "28203", "28203", "28204"],  # 28204 has a single parcel
            "parcel_id": ["p1", "p2", "p3", "p9"],
            "sale_date": [date(2026, 1, 1)] * 4,
        }
    )
    out = compute_turnover_forecast(df, _cfg(min_parcels_per_area=3), as_of)
    assert "28203" in set(out["area"])  # 3 parcels -> kept
    assert "28204" not in set(out["area"])  # 1 parcel < floor -> suppressed


def test_turnover_ignores_future_dated_but_keeps_parcel() -> None:
    as_of = date(2026, 7, 15)
    df = pd.DataFrame(
        {
            "area": ["28203", "28203", "28203"],
            "parcel_id": ["p1", "p2", "p3"],
            "sale_date": [date(2030, 1, 1), date(2026, 1, 1), None],  # p1 future-dated
        }
    )
    out = compute_turnover_forecast(df, _cfg(), as_of)
    row = out.iloc[0]
    assert row["parcel_base"] == 3  # future-dated parcel still in the denominator
    # only p2 counts as a recent sale: 1/1yr/3 = 0.3333...
    assert round(float(row["observed_annual_rate"]), 4) == 0.3333


def test_turnover_dedupes_condo_pid_to_one_parcel() -> None:
    as_of = date(2026, 7, 15)
    # Same PID appears 3x (condo units share a PID); turnover is a per-parcel rate, so it counts once,
    # keeping the most-recent sale.
    df = pd.DataFrame(
        {
            "area": ["28202", "28202", "28202", "28202"],
            "parcel_id": ["c1", "c1", "c1", "p2"],
            "sale_date": [date(2020, 1, 1), date(2026, 2, 1), date(2015, 1, 1), None],
        }
    )
    out = compute_turnover_forecast(df, _cfg(min_parcels_per_area=1), as_of)
    row = out.iloc[0]
    assert row["parcel_base"] == 2  # c1 (deduped) + p2
    # most-recent c1 sale (2026-02) is recent: 1/1yr/2 = 0.5
    assert row["observed_annual_rate"] == 0.5


def test_turnover_condo_pid_null_counit_keeps_real_sale() -> None:
    # REGRESSION (principal-engineer-critic BLOCK): a condo/multi-unit PID whose units include a
    # NULL-sale co-unit must keep the REAL sale, not the NaT. With the wrong na_position the dedup
    # kept the never-sold row and zeroed turnover in condo-dense ZIPs.
    as_of = date(2026, 7, 15)
    df = pd.DataFrame(
        {
            "area": ["28202", "28202", "28202"],
            "parcel_id": ["c1", "c1", "p2"],  # c1 = condo PID: one real recent sale + one NULL unit
            "sale_date": [date(2026, 3, 1), None, None],
        }
    )
    out = compute_turnover_forecast(df, _cfg(min_parcels_per_area=1), as_of)
    row = out.iloc[0]
    assert row["parcel_base"] == 2  # c1 (deduped) + p2
    # c1's real 2026-03 sale must survive the dedup: 1 recent sale / 1yr / 2 parcels = 0.5, NOT 0.0.
    assert row["observed_annual_rate"] == 0.5


def test_turnover_empty_input() -> None:
    out = compute_turnover_forecast(pd.DataFrame(), _cfg(), date(2026, 7, 15))
    assert out.empty


def test_tenure_histogram_bands_and_counts() -> None:
    years = [0.02, 0.5, 2.0, 4.0, 7.0, 12.0, 30.0]
    hist = tenure_histogram(years, [1, 3, 5, 10])
    labels = [b["label"] for b in hist]
    counts = {b["label"]: b["count"] for b in hist}
    assert labels == ["0-1 yr", "1-3 yr", "3-5 yr", "5-10 yr", "10+ yr"]
    assert counts["0-1 yr"] == 2  # 0.02, 0.5
    assert counts["1-3 yr"] == 1  # 2.0
    assert counts["3-5 yr"] == 1  # 4.0
    assert counts["5-10 yr"] == 1  # 7.0
    assert counts["10+ yr"] == 2  # 12.0, 30.0
    # open-ended top band carries no upper bound
    assert hist[-1]["upper"] is None


def test_tenure_histogram_ignores_negative() -> None:
    hist = tenure_histogram([-1.0, 0.5, 2.0], [1, 3])
    total = sum(int(b["count"]) for b in hist)  # type: ignore[arg-type]
    assert total == 2  # the negative (future-dated) value is dropped


def test_turnover_config_is_committed(config: AppConfig) -> None:
    """The committed config.yaml carries an explicit turnover section (D5: no magic numbers)."""
    t = config.turnover
    assert t.recent_window_years > 0
    assert t.lookback_years >= t.recent_window_years
    assert 0.0 <= t.smoothing_weight <= 1.0
    assert t.tenure_edges == sorted(t.tenure_edges)
