"""Purchasing-trend aggregation (handoff §4a).

Three trend families, all grouped by (area) x (period) per config.trends:
  - price/sqft over time: median sale_price / heated_sqft per bucket. GUARD divide-by-zero —
    rows with null/zero sqft are excluded from the ratio, not counted as zero.
  - sales volume & velocity: count of sales per bucket; velocity = period-over-period change.
  - buyer/seller accumulation flow: net parcels gained/lost per owner-fingerprint over a
    window; surface net-accumulators (ties into multi_home).

Writes to derived trend tables. Buckets with fewer than config.trends.min_sales_per_bucket
sales are suppressed (noise + small-cell privacy).

*** v1 DATA NOTE: the resolved CAMA source carries NO square footage. ***
`heated_sqft` is always null in v1, so price_per_sqft_by_area yields an empty frame unless a
sqft column is supplied (e.g. from a future building-detail source). The divide-by-zero guard
is implemented and unit-tested regardless, so the metric is correct the moment sqft exists.
Volume, velocity, and accumulation flow all work off the v1 data today.
"""

from __future__ import annotations

import pandas as pd

from mecklenburg_housing.config import TrendsConfig


def _period_bucket(sale_date: pd.Series, period: str) -> pd.Series:
    """Bucket sale dates into "YYYY-MM" (month) or "YYYY-Qn" (quarter) labels."""
    dt = pd.to_datetime(sale_date, errors="coerce")
    if period == "quarter":
        return dt.dt.year.astype("Int64").astype(str) + "-Q" + dt.dt.quarter.astype("Int64").astype(str)
    return dt.dt.strftime("%Y-%m")


def one_row_per_sale(owner_sales: pd.DataFrame) -> pd.DataFrame:
    """Collapse per-OWNER rows to one row per SALE.

    owner_parcel holds one row per owner, so a home bought by "SMITH JOHN & JANE" appears twice and
    would count as two sales (and could lift a one-sale bucket past the small-cell floor).

    The key is (parcel_id, sale_date, sale_price), not parcel_id alone: condo units share a PID but
    sell separately. Limit: two units of one PID sold the same day at the same price count once.
    """
    return owner_sales.drop_duplicates(subset=["parcel_id", "sale_date", "sale_price"])


def price_per_sqft_by_area(sales: pd.DataFrame, cfg: TrendsConfig) -> pd.DataFrame:
    """Median price/sqft per (area x period). Excludes null/zero sqft rows (handoff §4a).

    Input columns: area (cfg.group_by grain), sale_date, sale_price, heated_sqft.
    Output columns: area, period, metric="price_per_sqft", value (median), sample_size.
    Buckets under cfg.min_sales_per_bucket are dropped.
    """
    cols = ["area", "period", "metric", "value", "sample_size"]
    required = {"area", "sale_date", "sale_price", "heated_sqft"}
    if sales.empty or not required.issubset(sales.columns):
        return pd.DataFrame(columns=cols)

    df = sales.copy()
    # GUARD: drop rows with null/zero sqft or null price — never treat missing sqft as zero.
    df = df[df["heated_sqft"].notna() & (df["heated_sqft"] > 0) & df["sale_price"].notna()]
    df = df[df["sale_price"] > 0]
    if df.empty:
        return pd.DataFrame(columns=cols)

    df["ppsf"] = df["sale_price"] / df["heated_sqft"]
    df["period"] = _period_bucket(df["sale_date"], cfg.period)
    df = df[df["period"].notna() & (df["period"] != "NaT")]

    grp = df.groupby(["area", "period"])
    out = grp["ppsf"].median().reset_index(name="value")
    out["sample_size"] = grp["ppsf"].size().reset_index(name="n")["n"]
    out = out[out["sample_size"] >= cfg.min_sales_per_bucket]
    out["metric"] = "price_per_sqft"
    return out[cols].reset_index(drop=True)


def sales_volume_velocity(sales: pd.DataFrame, cfg: TrendsConfig) -> pd.DataFrame:
    """Sales count per (area x period) and period-over-period velocity.

    Input columns: area, sale_date. Output: rows with metric in
    {"sales_volume", "velocity"}, value, sample_size (= volume). Velocity for the first
    period of each area is 0 (no prior bucket). Volume is a count, so small-cell suppression
    is applied to the volume metric only (velocity is a delta, less identifying).
    """
    cols = ["area", "period", "metric", "value", "sample_size"]
    required = {"area", "sale_date"}
    if sales.empty or not required.issubset(sales.columns):
        return pd.DataFrame(columns=cols)

    df = sales.copy()
    df["period"] = _period_bucket(df["sale_date"], cfg.period)
    df = df[df["period"].notna() & (df["period"] != "NaT")]
    if df.empty:
        return pd.DataFrame(columns=cols)

    vol = df.groupby(["area", "period"]).size().reset_index(name="value")
    vol = vol.sort_values(["area", "period"]).reset_index(drop=True)

    # Velocity = change in volume vs the prior period within the same area.
    vol["velocity"] = vol.groupby("area")["value"].diff().fillna(0.0)

    volume_rows = vol[vol["value"] >= cfg.min_sales_per_bucket].copy()
    volume_rows["metric"] = "sales_volume"
    volume_rows["sample_size"] = volume_rows["value"].astype(int)
    volume_rows = volume_rows[cols]

    velocity_rows = vol.copy()
    velocity_rows["metric"] = "velocity"
    velocity_rows["sample_size"] = velocity_rows["value"].astype(int)
    velocity_rows["value"] = velocity_rows["velocity"]
    velocity_rows = velocity_rows[cols]

    return pd.concat([volume_rows, velocity_rows], ignore_index=True)


def accumulation_flow(sales: pd.DataFrame, cfg: TrendsConfig) -> pd.DataFrame:
    """Net parcels gained/lost per owner-fingerprint over a window (handoff §4a).

    v1 has only the CURRENT owner per parcel plus that parcel's most-recent sale date (no
    grantor side), so "flow" here = count of parcels a fingerprint ACQUIRED within the window,
    surfacing net-accumulators. This is an acquisition count, not a full buy/sell net (the
    sell side needs deeds, v2). Documented as such.

    Input columns: fingerprint, sale_date. Optional: window_start (a date). Output:
    fingerprint, parcels_acquired — sorted descending, so the top accumulators lead.
    """
    cols = ["fingerprint", "parcels_acquired"]
    required = {"fingerprint", "sale_date"}
    if sales.empty or not required.issubset(sales.columns):
        return pd.DataFrame(columns=cols)

    df = sales.copy()
    df["sale_date"] = pd.to_datetime(df["sale_date"], errors="coerce")
    df = df[df["sale_date"].notna() & df["fingerprint"].notna()]
    if "window_start" in df.columns:
        ws = pd.to_datetime(df["window_start"], errors="coerce")
        df = df[df["sale_date"] >= ws]
    if df.empty:
        return pd.DataFrame(columns=cols)

    out = (
        df.groupby("fingerprint")
        .size()
        .reset_index(name="parcels_acquired")
        .sort_values("parcels_acquired", ascending=False)
        .reset_index(drop=True)
    )
    return out
