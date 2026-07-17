"""SQLAlchemy ORM models for Postgres + PostGIS (handoff §5).

STAGING tables hold raw source pulls; DERIVED tables hold resolved owners + precomputed
analytics that the API serves.

PII posture (handoff §6): owner_name is stored in full (public record) but is only ever
returned MASKED by default through the API. There is intentionally no bulk owner-list table
exposed to an unauthenticated route — the API composes masked aggregates from these tables.

Migrations: schema is created via db.schema.create_all() for v1 (single greenfield DB). If
the schema starts churning, introduce Alembic — deferred until there's a reason.
"""

from __future__ import annotations

from datetime import date

from geoalchemy2 import Geometry
from sqlalchemy import Date, Float, ForeignKey, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base for all models."""


# --- STAGING ----------------------------------------------------------------------------


class StagingParcel(Base):
    """Raw POLARIS geometry-only pull (field_map.yaml parcels_geometry). Replaced each ingest."""

    __tablename__ = "staging_parcel"

    parcel_id: Mapped[str] = mapped_column(String, primary_key=True)  # PID
    nc_pin: Mapped[str | None] = mapped_column(String, nullable=True)
    object_id: Mapped[int] = mapped_column(Integer)
    # Nullable (BUG #2): a parcel whose geometry can't be parsed (e.g. shapely TopologyException,
    # see arcgis_client.arcgis_rings_to_wkt) still loads with NULL geom so its attribute join is
    # never lost. The loader converts geom_wkt == "" into NULL here.
    geom: Mapped[object | None] = mapped_column(
        Geometry(geometry_type="MULTIPOLYGON", srid=4326), nullable=True
    )


class StagingCama(Base):
    """Raw CAMA attribute pull (attribute_field_map.yaml). Columns are the LOGICAL fields.

    CONDO / MULTI-UNIT PARCELS (BUG #3): the real CAMA source returns MULTIPLE rows per PID for
    condos and multi-unit parcels — one row per unit, each with a DISTINCT owner, all sharing the
    same 8-char PID (e.g. '07321C99'). Those extra owners are exactly the multi-owner case the
    tool exists to surface, so we must preserve every row rather than drop to one-per-PID.
    Therefore the PK is a surrogate `id`, NOT `parcel_id`; `parcel_id` is a non-unique indexed
    column. Downstream resolve keys owners by (fingerprint, parcel_id), so each unit's owner is
    kept and a single condo PID can legitimately map to several owners.
    """

    __tablename__ = "staging_cama"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parcel_id: Mapped[str] = mapped_column(String, index=True)  # PID (NON-unique: condos share it)
    owner_name: Mapped[str | None] = mapped_column(String, nullable=True)  # full — MASKED at API
    owner2_last: Mapped[str | None] = mapped_column(String, nullable=True)  # co-owner surname
    owner2_first: Mapped[str | None] = mapped_column(String, nullable=True)
    owner_mail_street: Mapped[str | None] = mapped_column(String, nullable=True)
    owner_mail_street2: Mapped[str | None] = mapped_column(String, nullable=True)
    owner_mail_city: Mapped[str | None] = mapped_column(String, nullable=True)
    owner_mail_state: Mapped[str | None] = mapped_column(String, nullable=True)
    owner_mail_zip: Mapped[str | None] = mapped_column(String, nullable=True)
    situs_address: Mapped[str | None] = mapped_column(String, nullable=True)
    # Situs (property) ZIP from the MasterAddress join (BUG #4). The situs STRING carries no ZIP,
    # so trends (which group by property area) read this column, not a parse of situs_address.
    situs_zip: Mapped[str | None] = mapped_column(String, nullable=True)
    land_use_code: Mapped[str | None] = mapped_column(String, nullable=True)
    sale_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    sale_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    deed_book: Mapped[str | None] = mapped_column(String, nullable=True)
    deed_page: Mapped[str | None] = mapped_column(String, nullable=True)
    assessed_value: Mapped[float | None] = mapped_column(Float, nullable=True)  # amt_totalvalue
    heated_sqft: Mapped[float | None] = mapped_column(Float, nullable=True)  # null from v1 source
    year_built: Mapped[int | None] = mapped_column(Integer, nullable=True)  # null from v1 source


class StagingDeed(Base):
    """Raw Register of Deeds conveyance rows from the bulk export (deeds_field_map.yaml)."""

    __tablename__ = "staging_deed"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    grantor: Mapped[str | None] = mapped_column(String, nullable=True)  # PII — MASKED at API
    grantee: Mapped[str | None] = mapped_column(String, nullable=True)  # PII — MASKED at API
    doc_type: Mapped[str | None] = mapped_column(String, nullable=True)
    book: Mapped[str | None] = mapped_column(String, nullable=True)
    page: Mapped[str | None] = mapped_column(String, nullable=True)
    record_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    consideration: Mapped[float | None] = mapped_column(Float, nullable=True)
    parcel_id: Mapped[str | None] = mapped_column(String, nullable=True)  # often absent (older)


# --- DERIVED ----------------------------------------------------------------------------


class Owner(Base):
    """Resolved owner fingerprint (handoff §3). entity_type stored on every owner (auditable)."""

    __tablename__ = "owner"

    fingerprint: Mapped[str] = mapped_column(String, primary_key=True)
    # Opaque, stable hash of the fingerprint (BUG #6). This is the ONLY owner identifier that ever
    # leaves the server as `ownerId`; the raw `fingerprint` (which contains the unmasked name +
    # mailing address) is NEVER serialized to a client. Indexed + unique so the reveal route can
    # look an owner up by the hash the client echoes back. See resolve/owner_id.py.
    owner_id: Mapped[str] = mapped_column(String, index=True, unique=True)
    normalized_name: Mapped[str] = mapped_column(String)  # not raw PII; the masked display name
    entity_type: Mapped[str] = mapped_column(String)  # "INDIVIDUAL" | "ENTITY"


class MultiHomeFlag(Base):
    """Precomputed multi-home tier per INDIVIDUAL fingerprint (handoff §4b)."""

    __tablename__ = "multi_home_flag"

    fingerprint: Mapped[str] = mapped_column(ForeignKey("owner.fingerprint"), primary_key=True)
    tier: Mapped[str] = mapped_column(String)  # "2" | "3-5" | "6+"
    parcel_count: Mapped[int] = mapped_column(Integer)
    total_assessed_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    geographic_spread: Mapped[int] = mapped_column(Integer, default=0)  # distinct situs ZIPs


class MultiHomeParcel(Base):
    """Parcel list backing a multi-home flag, so the flag is inspectable (handoff §4b output)."""

    __tablename__ = "multi_home_parcel"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fingerprint: Mapped[str] = mapped_column(ForeignKey("multi_home_flag.fingerprint"))
    parcel_id: Mapped[str] = mapped_column(String)


class RecentMoverFlag(Base):
    """v1 recent single-sale mover (CAMA last-sale-date only). NOT deed hold-time.

    v1 defers deeds (Kirk-confirmed), so this is the shipped movers table: one row per
    (fingerprint, parcel) that has a most-recent sale, with is_recent per the configured window.
    The v2 deed-based median-hold-time model (FrequentMoverFlag) is kept below, unused in v1.
    """

    __tablename__ = "recent_mover_flag"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fingerprint: Mapped[str] = mapped_column(ForeignKey("owner.fingerprint"))
    parcel_id: Mapped[str] = mapped_column(String)
    recent_sale: Mapped[date] = mapped_column(Date)
    years_since_sale: Mapped[float] = mapped_column(Float)
    is_recent: Mapped[bool] = mapped_column()


class FrequentMoverFlag(Base):
    """Precomputed frequent-mover result per fingerprint (handoff §4c). v2 — DEEDS DEFERRED.

    Unused in v1 (see RecentMoverFlag). Kept so the deed-chain median-hold-time output has a
    home the moment the §161-10 export lands.
    """

    __tablename__ = "frequent_mover_flag"

    fingerprint: Mapped[str] = mapped_column(ForeignKey("owner.fingerprint"), primary_key=True)
    flagged: Mapped[bool] = mapped_column()
    median_hold_years: Mapped[float] = mapped_column(Float)
    transaction_count: Mapped[int] = mapped_column(Integer)
    # Interval list is stored in a child table (omitted here) so the pattern stays inspectable.


class TurnoverForecast(Base):
    """Precomputed AGGREGATE turnover forecast per area (ZIP). No per-owner identity (C3).

    One row per situs ZIP that clears the small-cell floor (config.turnover.min_parcels_per_area).
    `projected_annual_rate` is the naive base-rate estimate of the SHARE of that ZIP's homes likely
    to change hands in a year (analytics/turnover.py) — an area statistic, never a statement about
    any household. Replaced by a deed hold-time (survival) model in v2.
    """

    __tablename__ = "turnover_forecast"

    area: Mapped[str] = mapped_column(String, primary_key=True)  # situs ZIP
    parcel_base: Mapped[int] = mapped_column(Integer)  # housing-stock denominator (distinct parcels)
    observed_annual_rate: Mapped[float] = mapped_column(Float)  # recent-window turnover rate
    baseline_annual_rate: Mapped[float] = mapped_column(Float)  # long-run average turnover rate
    projected_annual_rate: Mapped[float] = mapped_column(Float)  # blended forecast (share/yr)
    projected_sales: Mapped[float] = mapped_column(Float)  # projected sales over the horizon
    sample_size: Mapped[int] = mapped_column(Integer)  # = parcel_base (buckets under floor not written)


class TrendBucket(Base):
    """Precomputed trend aggregate per (area x period x metric) (handoff §4a). Small-cell suppressed."""

    __tablename__ = "trend_bucket"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    area: Mapped[str] = mapped_column(String)  # zip or neighborhood
    period: Mapped[str] = mapped_column(String)  # e.g. "2026-03"
    metric: Mapped[str] = mapped_column(String)  # "price_per_sqft" | "sales_volume" | "velocity"
    value: Mapped[float] = mapped_column(Float)
    sample_size: Mapped[int] = mapped_column(Integer)  # buckets under threshold are not written
