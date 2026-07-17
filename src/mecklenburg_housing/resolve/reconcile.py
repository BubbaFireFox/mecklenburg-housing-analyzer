"""Reconcile POLARIS/CAMA parcels with Register of Deeds records (handoff §2, §5).

*** DEFERRED TO v2 — DEEDS ARE NOT INGESTED IN v1 (Kirk-confirmed). ***

v1 does NOT build real hold-time history. The frequent-mover feature ships as "recent
single-sale movers" derived from the CAMA last-sale-date only (analytics/frequent_movers.py).
This module — the PID/book-page join of geometry+CAMA to the grantor/grantee deed chain — is
kept as a clearly-marked stub for when the paid §161-10 deeds export lands.

When built (v2): join on parcel_id (PID) where the deed carries it, plus deed book/page and
normalized grantor/grantee names. Older deeds are NOT parcel-stamped, so expect a fuzzy join
for the pre-parcel-stamp window (handoff §2). Each matched chain carries a confidence so
frequent-mover output can be filtered by join quality. Output: per owner-fingerprint, an
ordered chain of (parcel, purchase_date, sale_date) feeding hold-time analysis.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from mecklenburg_housing.types import CamaRow, DeedRecord


@dataclass(frozen=True, slots=True)
class TransactionInterval:
    """One hold interval for one fingerprint on one property (handoff §4c)."""

    fingerprint: str
    parcel_id: str | None
    purchase_date: date
    sale_date: date | None  # None => currently held; hold time measured to as_of_date
    join_confidence: float  # 1.0 = exact PID match; < 1.0 = fuzzy book/page + name match


def reconcile(
    parcels: Iterable[CamaRow],
    deeds: Iterable[DeedRecord],
) -> list[TransactionInterval]:
    """Build per-fingerprint transaction chains by matching deeds to parcels.

    A purchase = fingerprint appears as grantee; the matching sale = same fingerprint later
    appears as grantor on the same parcel / book-page lineage (handoff §4c). Prefer exact
    PID joins; fall back to (book, page) lineage + normalized grantor/grantee for older
    records, stamping a lower join_confidence.

    v2 STUB: deeds are not ingested in v1. Ordering by record_date reconstructs the
    buy -> sell sequence once the deeds export exists.
    """
    raise NotImplementedError(
        "reconcile() is a v2 stub — deeds ingestion is deferred (Kirk-confirmed). v1 movers "
        "come from CAMA last-sale-date via analytics.frequent_movers, not this deed chain."
    )
