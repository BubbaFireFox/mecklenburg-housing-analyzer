"""Shared domain types passed between pipeline stages.

Thin, typed records so ingest -> normalize -> classify -> reconcile -> load -> analytics
have a stable contract. Storage-layer ORM models live in db/models.py; these are the
in-memory transfer objects.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum


class EntityType(str, Enum):
    """Owner-string classification (handoff §3). Default views show INDIVIDUAL only."""

    INDIVIDUAL = "INDIVIDUAL"
    ENTITY = "ENTITY"  # LLC/trust/corp/etc. — kept queryable so the filter is auditable


class MoveDirection(str, Enum):
    """Which side of a deed a fingerprint sits on."""

    BOUGHT = "BOUGHT"  # appears as grantee
    SOLD = "SOLD"  # appears as grantor


@dataclass(frozen=True, slots=True)
class ParcelGeometry:
    """One row from the POLARIS geometry-only layer (field_map.yaml parcels_geometry)."""

    parcel_id: str  # PID — the join key
    nc_pin: str | None
    object_id: int
    geom_wkt: str  # geometry as WKT, SRID 4326 (loaded into a PostGIS column downstream)
    # NOTE: owner/address/land-use/sale/sqft are NOT here — they arrive via CamaRow.


@dataclass(frozen=True, slots=True)
class CamaRow:
    """One row from the CAMA attribute source (attribute_field_map.yaml).

    RESOLVED 2026-07-15 to the Mecklenburg "Tax Parcel Ownership" feature service. Field
    names are logical; the real source columns are mapped in that YAML. Attribute fields stay
    Optional because individual rows carry nulls (e.g. missing sale price).

    NOTE: `heated_sqft` and `year_built` are ALWAYS None from the resolved source — that view
    has no square-footage or year-built column. They remain on the type so the pipeline shape
    is stable if a building-detail source is added in v2; today they are documented gaps.
    `assessed_value` (amt_totalvalue) is present and used in place of a value-per-sqft signal.
    """

    parcel_id: str
    owner_name: str | None
    owner2_last: str | None
    owner2_first: str | None
    owner_mail_street: str | None
    owner_mail_street2: str | None
    owner_mail_city: str | None
    owner_mail_state: str | None
    owner_mail_zip: str | None
    situs_address: str | None
    # SITUS (physical property) ZIP. BUG #4: the CAMA situs string ends in "... CHARLOTTE NC" with
    # NO trailing ZIP, so it can't be parsed off situs_address. This is populated by a join to the
    # MasterAddress service on PID (ingest/master_address_client.py). Trends group by property area,
    # so this — NOT the owner's mailing ZIP — is the correct area key. None when unmatched.
    situs_zip: str | None
    land_use_code: str | None
    sale_date: date | None
    sale_price: float | None
    deed_book: str | None
    deed_page: str | None
    assessed_value: float | None
    heated_sqft: float | None  # always None from the v1 source (documented gap)
    year_built: int | None  # always None from the v1 source (documented gap)


@dataclass(frozen=True, slots=True)
class DeedRecord:
    """One conveyance row from the Register of Deeds bulk export (deeds_field_map.yaml)."""

    grantor: str | None
    grantee: str | None
    doc_type: str | None
    book: str | None
    page: str | None
    record_date: date | None
    consideration: float | None
    parcel_id: str | None  # often absent on older deeds — reconcile.py handles the fallback


@dataclass(frozen=True, slots=True)
class OwnerFingerprint:
    """Resolved owner identity (handoff §3). Groups parcels/deeds that are the same owner."""

    fingerprint: str  # normalized_name + "|" + normalized_mailing_address
    normalized_name: str
    normalized_mailing: str
    entity_type: EntityType
