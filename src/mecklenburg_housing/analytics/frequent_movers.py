"""Frequent-mover flag.

*** v1 vs v2 ***
The handoff §4c design (median hold time over the grantor/grantee deed chain) is the v2 target
and lives in `compute_frequent_movers` below — a STUB, because deeds are DEFERRED for v1
(Kirk-confirmed). POLARIS/CAMA carry only the single most-recent sale per parcel, which cannot
express hold time or move frequency.

v1 ships `compute_recent_movers`: it derives "RECENT SINGLE-SALE MOVERS" from the CAMA
last-sale-date only — parcels whose most-recent sale falls within config.frequent_mover
.recent_sale_years of the as-of date. This is explicitly NOT hold-time and NOT a frequency
measure; the output (and the API) label it as a v1 proxy. It is replaced by the deed-chain
computation in v2.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from mecklenburg_housing.config import FrequentMoverConfig
from mecklenburg_housing.resolve.reconcile import TransactionInterval


@dataclass(frozen=True, slots=True)
class MoverResult:
    """Per-fingerprint frequent-mover output (handoff §4c). Inspectable by design. (v2)"""

    fingerprint: str
    flagged: bool
    median_hold_years: float
    transaction_count: int
    intervals: tuple[TransactionInterval, ...]  # the full list so the pattern is auditable


@dataclass(frozen=True, slots=True)
class RecentMoverResult:
    """v1 recent single-sale mover (CAMA last-sale-date only).

    `recent_sale` is the parcel's most-recent sale date. `is_recent` is True when that sale is
    within config.frequent_mover.recent_sale_years of the as-of date. This is a v1 proxy: a
    single recent move, NOT a move-frequency or hold-time signal. Labeled as such everywhere.
    """

    fingerprint: str
    parcel_id: str
    recent_sale: date
    years_since_sale: float
    is_recent: bool


def compute_recent_movers(
    parcel_sales: Iterable[tuple[str, str, date | None]],
    cfg: FrequentMoverConfig,
    as_of: date,
) -> list[RecentMoverResult]:
    """v1 recent-mover detection from CAMA last-sale-date.

    Input: iterable of (fingerprint, parcel_id, last_sale_date). Rows with no sale date are
    skipped (we can't call them recent or not). Output: one RecentMoverResult per (fingerprint,
    parcel) that HAS a sale date, with is_recent set per the configured window. Returning both
    recent and non-recent rows keeps the result inspectable rather than silently filtered.

    R5: a FUTURE-dated sale (bad source row) yields a NEGATIVE years_since_sale. The movers
    endpoint orders by years_since_sale ASC, so a negative row would sort to the TOP of "most
    recent movers" — a garbage row masquerading as the freshest. We DROP negative-years rows here,
    at compute time, so the bad data never reaches the derived table (belt-and-suspenders with the
    endpoint's `years_since_sale >= 0` guard).
    """
    results: list[RecentMoverResult] = []
    for fingerprint, parcel_id, last_sale in parcel_sales:
        if last_sale is None:
            continue
        years = (as_of - last_sale).days / 365.25
        if years < 0:
            # Future-dated sale = corrupt source row. Skip it rather than let it sort to the top.
            continue
        results.append(
            RecentMoverResult(
                fingerprint=fingerprint,
                parcel_id=parcel_id,
                recent_sale=last_sale,
                years_since_sale=round(years, 3),
                is_recent=years <= cfg.recent_sale_years,
            )
        )
    return results


def compute_frequent_movers(
    intervals: Iterable[TransactionInterval],
    cfg: FrequentMoverConfig,
    as_of: date,
) -> list[MoverResult]:
    """v2 STUB — deed-chain median-hold-time flag (handoff §4c).

    Deeds are deferred for v1. When built: per fingerprint, compute hold-years for each
    interval (using as_of for open intervals), take the median, and set flagged =
    (count >= cfg.min_transactions AND median < cfg.median_hold_years). Always return the
    result (flagged or not) so single-move owners are visibly not-flagged, not dropped.
    """
    raise NotImplementedError(
        "compute_frequent_movers() is a v2 stub — it needs the Register of Deeds grantor/"
        "grantee chain, which v1 does not ingest. Use compute_recent_movers() for v1."
    )
