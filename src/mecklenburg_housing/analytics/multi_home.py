"""Tiered multi-property owner flag (handoff §4b).

Restrict to RESIDENTIAL parcels (land-use codes in attribute_field_map residential_codes)
owned by INDIVIDUAL fingerprints. Count distinct residential parcels per fingerprint and
assign a tier from config.multi_home.tiers (2 / 3-5 / 6+; 1 is unflagged).

Output per flagged fingerprint: tier, parcel count + list, total assessed value, geographic
spread (distinct situs ZIPs). Writes to a derived multi-home table.

The residential + INDIVIDUAL filtering happens UPSTREAM (the caller passes already-filtered
rows), so this module is purely the counting + tiering step and stays trivially testable.
"""

from __future__ import annotations

import pandas as pd

from mecklenburg_housing.config import MultiHomeConfig


def tier_for_count(count: int, cfg: MultiHomeConfig) -> str | None:
    """Return the tier label for a residential-parcel count, or None if unflagged.

    Tiers are [min, max] inclusive; the final tier's max is None (open-ended). A count below
    the smallest tier's min (i.e. a single home) returns None and is not flagged.
    """
    for tier in cfg.tiers:
        low = tier.min
        high = tier.max
        if count >= low and (high is None or count <= high):
            return tier.label
    return None


def compute_multi_home(owned_parcels: pd.DataFrame, cfg: MultiHomeConfig) -> pd.DataFrame:
    """Assign multi-home tiers to INDIVIDUAL fingerprints.

    Input columns (one row per (fingerprint, residential parcel), pre-filtered to INDIVIDUAL +
    RESIDENTIAL upstream):
        fingerprint, parcel_id, assessed_value (nullable), situs_zip (nullable)

    Output columns (one row per FLAGGED fingerprint; single-home fingerprints dropped):
        fingerprint, tier, parcel_count, parcel_ids (list), total_assessed_value,
        geographic_spread (distinct situs ZIP count)
    """
    empty = pd.DataFrame(
        columns=[
            "fingerprint",
            "tier",
            "parcel_count",
            "parcel_ids",
            "total_assessed_value",
            "geographic_spread",
        ]
    )
    if owned_parcels.empty:
        return empty

    # Count DISTINCT parcels per fingerprint (a parcel appearing twice must not double-count).
    deduped = owned_parcels.drop_duplicates(subset=["fingerprint", "parcel_id"])

    grouped = deduped.groupby("fingerprint")
    records: list[dict[str, object]] = []
    for fingerprint, group in grouped:
        count = int(group["parcel_id"].nunique())
        tier = tier_for_count(count, cfg)
        if tier is None:  # single-home / below smallest tier -> unflagged, not written
            continue
        assessed = (
            float(group["assessed_value"].dropna().sum())
            if "assessed_value" in group
            else 0.0
        )
        spread = (
            int(group["situs_zip"].dropna().nunique()) if "situs_zip" in group else 0
        )
        records.append(
            {
                "fingerprint": fingerprint,
                "tier": tier,
                "parcel_count": count,
                "parcel_ids": sorted(group["parcel_id"].unique().tolist()),
                "total_assessed_value": assessed,
                "geographic_spread": spread,
            }
        )

    if not records:
        return empty
    return pd.DataFrame.from_records(records)
