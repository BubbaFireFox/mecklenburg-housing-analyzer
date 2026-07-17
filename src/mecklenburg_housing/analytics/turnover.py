"""Aggregate turnover forecasting + tenure distribution (mission-aligned prediction).

WHAT THIS IS — AND DELIBERATELY IS NOT.
The tool must never predict when a SPECIFIC person/family will move: that is a per-person
targeting capability the C3 "no reverse-search-by-person" guardrail and the acceptable-use
disclaimer (no harassment/stalking, NC Ch.15C) exist to prevent. It is also not supportable by
v1 data (one sale date per parcel, no hold-time history). So prediction here is AGGREGATE only —
a per-AREA turnover rate, never a per-owner one.

`compute_turnover_forecast` estimates, per situs ZIP, the SHARE of homes likely to change hands
in the next year. It is a NAIVE BASE-RATE forecast (a blend of the recent observed turnover rate
and a longer-run average), explicitly labeled as such — not a machine-learned model, and not a
statement about any household. v2's Register-of-Deeds chain would replace the base rate with a
real hold-time (survival) distribution; the interface here stays the same when it lands.

`tenure_histogram` gives the AGGREGATE distribution of "years since last sale" across homes — the
honest, non-identifying answer to "how long do people stay?", replacing the single "0.0 years"
number that collapses when the freshest sales are only days old.

Both functions are pure (no DB, no network); batch.py feeds them owner_parcel rows and persists
the results to derived tables the API serves.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

import pandas as pd

from mecklenburg_housing.config import TurnoverConfig

# Output columns for compute_turnover_forecast (kept stable — batch.py + the API depend on them).
_FORECAST_COLS = [
    "area",
    "parcel_base",
    "observed_annual_rate",
    "baseline_annual_rate",
    "projected_annual_rate",
    "projected_sales",
    "sample_size",
]


def _years_ago(as_of: date, years: float) -> pd.Timestamp:
    """The cutoff Timestamp `years` before `as_of` (365.25-day years, matching recent-mover math)."""
    return pd.Timestamp(as_of) - pd.Timedelta(days=years * 365.25)


def compute_turnover_forecast(
    parcels: pd.DataFrame, cfg: TurnoverConfig, as_of: date
) -> pd.DataFrame:
    """Per-area (ZIP) turnover forecast. AGGREGATE ONLY — no per-owner output (C3).

    Input columns: `area` (situs ZIP), `parcel_id`, `sale_date` (date | NaT for never-observed).
    A parcel with no sale date still counts toward the housing-stock DENOMINATOR (it is a home
    that simply hasn't turned over in the observed record); it just contributes nothing to the
    sale counts. Rows are de-duplicated to one per (area, parcel_id), keeping the most recent
    sale — condos share a PID across units, but turnover is a per-parcel rate.

    Method (naive base rate, honestly labeled):
      observed_annual_rate = (parcels sold within recent_window_years) / recent_window_years
                             / parcel_base
      baseline_annual_rate = (parcels sold within lookback_years)      / lookback_years
                             / parcel_base
      projected_annual_rate = w*observed + (1-w)*baseline   (w = cfg.smoothing_weight)
      projected_sales       = projected_annual_rate * parcel_base * horizon_months/12

    Areas with fewer than cfg.min_parcels_per_area parcels are SUPPRESSED (small-cell: a rate over
    a tiny denominator is both noisy and closer to identifying). Returns rows sorted by
    projected_annual_rate descending. Empty/blank areas are dropped.
    """
    if parcels.empty or not {"area", "parcel_id", "sale_date"}.issubset(parcels.columns):
        return pd.DataFrame(columns=_FORECAST_COLS)

    df = parcels[["area", "parcel_id", "sale_date"]].copy()
    df["area"] = df["area"].astype("string").str.strip()
    df = df[df["area"].notna() & (df["area"] != "")]
    df = df[df["parcel_id"].notna()]
    if df.empty:
        return pd.DataFrame(columns=_FORECAST_COLS)

    df["sale_date"] = pd.to_datetime(df["sale_date"], errors="coerce")
    # A future-dated sale is a corrupt source row (same rule as recent-movers R5): ignore the date
    # so it can't inflate a turnover rate, but keep the parcel in the denominator.
    df.loc[df["sale_date"] > pd.Timestamp(as_of), "sale_date"] = pd.NaT

    # One row per parcel, keeping its most-recent observed sale. `na_position="first"` is REQUIRED:
    # pandas sorts NaT LAST by default, so a plain sort_values + keep="last" would keep the NaT
    # (never-sold) row over a real sale for a multi-unit/condo PID whose units include a NULL sale
    # date — silently zeroing turnover in condo-dense ZIPs. Pushing NaT to the front means keep="last"
    # keeps the largest real date; a parcel with only NaT rows correctly keeps its single NaT.
    df = (
        df.sort_values("sale_date", na_position="first")
        .drop_duplicates(subset=["area", "parcel_id"], keep="last")
        .reset_index(drop=True)
    )

    recent_cutoff = _years_ago(as_of, cfg.recent_window_years)
    lookback_cutoff = _years_ago(as_of, cfg.lookback_years)
    df["_recent"] = df["sale_date"].notna() & (df["sale_date"] >= recent_cutoff)
    df["_lookback"] = df["sale_date"].notna() & (df["sale_date"] >= lookback_cutoff)

    grp = df.groupby("area")
    out = pd.DataFrame(
        {
            "parcel_base": grp["parcel_id"].size(),
            "sales_recent": grp["_recent"].sum(),
            "sales_lookback": grp["_lookback"].sum(),
        }
    ).reset_index()

    out = out[out["parcel_base"] >= cfg.min_parcels_per_area].copy()
    if out.empty:
        return pd.DataFrame(columns=_FORECAST_COLS)

    out["observed_annual_rate"] = (
        out["sales_recent"] / cfg.recent_window_years / out["parcel_base"]
    )
    out["baseline_annual_rate"] = (
        out["sales_lookback"] / cfg.lookback_years / out["parcel_base"]
    )
    w = cfg.smoothing_weight
    out["projected_annual_rate"] = (
        w * out["observed_annual_rate"] + (1.0 - w) * out["baseline_annual_rate"]
    )
    out["projected_sales"] = (
        out["projected_annual_rate"] * out["parcel_base"] * (cfg.projection_horizon_months / 12.0)
    )
    out["sample_size"] = out["parcel_base"].astype(int)

    out = out.sort_values("projected_annual_rate", ascending=False).reset_index(drop=True)
    # Round the rates so the wire/table isn't full of float noise; keep enough precision for %.
    for col in ("observed_annual_rate", "baseline_annual_rate", "projected_annual_rate"):
        out[col] = out[col].round(5)
    out["projected_sales"] = out["projected_sales"].round(1)
    return out[_FORECAST_COLS]


def tenure_bands(edges: list[float]) -> list[tuple[str, float, float | None]]:
    """Band definitions (label, lower, upper) from interior boundaries `edges`.

    e.g. [1, 3, 5, 10] -> [(0-1,0,1),(1-3,1,3),(3-5,3,5),(5-10,5,10),(10+,10,None)]. Shared by
    tenure_histogram (pure) and the API's SQL histogram so labels/bounds stay identical in both.
    """
    bounds = sorted(float(e) for e in edges)
    bands: list[tuple[str, float, float | None]] = []
    lower = 0.0
    for b in bounds:
        bands.append((f"{_fmt(lower)}-{_fmt(b)} yr", lower, b))
        lower = b
    bands.append((f"{_fmt(lower)}+ yr", lower, None))
    return bands


def tenure_histogram(
    years_since_sale: Iterable[float], edges: list[float]
) -> list[dict[str, object]]:
    """AGGREGATE distribution of years-since-last-sale into bands defined by `edges`.

    Returns one dict per band: {label, lower, upper (None for the open top band), count}. Counts
    are a coarse, non-identifying aggregate (how many HOMES fall in each tenure band) — the honest
    replacement for a single rounded "years since sale" number. Values below 0 (should not occur;
    future-dated rows are dropped upstream) are ignored.
    """
    values = [float(v) for v in years_since_sale if v is not None and float(v) >= 0]
    result: list[dict[str, object]] = []
    for label, lo, hi in tenure_bands(edges):
        if hi is None:
            count = sum(1 for v in values if v >= lo)
        else:
            count = sum(1 for v in values if lo <= v < hi)
        result.append({"label": label, "lower": lo, "upper": hi, "count": count})
    return result


def _fmt(v: float) -> str:
    """Compact band-edge label: drop a trailing .0 so bands read '1', '3', '10' not '1.0'."""
    return str(int(v)) if float(v).is_integer() else str(v)
