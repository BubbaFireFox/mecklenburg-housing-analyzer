"""Load pipeline outputs into Postgres + PostGIS (handoff §5).

Staging loads REPLACE (truncate + insert) — the latest pull is the source of truth. The one
exception is load_cama_delta, which replaces only the parcels in a partial pull. Derived
tables are rewritten by the analytics batch after each ingest. Nothing here runs per-request.

PostGIS: enable the extension once per database (db.schema.enable_postgis / create_all).

Batch size: rows are streamed in chunks so a full ~424k-parcel load doesn't hold every row in
one INSERT. Geometry is loaded as WKT via ST_GeomFromText(wkt, 4326) and forced to MULTIPOLYGON
to match the column type (single polygons are promoted).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from sqlalchemy import delete, text
from sqlalchemy.orm import Session

from mecklenburg_housing.db.models import StagingCama, StagingDeed
from mecklenburg_housing.types import CamaRow, DeedRecord, ParcelGeometry

_CHUNK = 5000


def _chunked[T](rows: Iterable[T], size: int = _CHUNK) -> Iterator[list[T]]:
    batch: list[T] = []
    for row in rows:
        batch.append(row)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def load_parcels(session: Session, parcels: Iterable[ParcelGeometry]) -> int:
    """Replace staging_parcel with the latest POLARIS geometry pull. Returns row count.

    Geometry is parsed from WKT into a PostGIS geometry and promoted to MULTIPOLYGON via
    ST_Multi. Rows with empty geometry (geom_wkt == "") are still loaded, with NULL geometry,
    so the attribute join is never lost just because a boundary is missing.
    """
    session.execute(text("TRUNCATE TABLE staging_parcel"))
    written = 0
    insert = text(
        """
        INSERT INTO staging_parcel (parcel_id, nc_pin, object_id, geom)
        VALUES (
            :parcel_id, :nc_pin, :object_id,
            CASE WHEN :geom_wkt = '' THEN NULL
                 ELSE ST_Multi(ST_GeomFromText(:geom_wkt, 4326)) END
        )
        ON CONFLICT (parcel_id) DO UPDATE SET
            nc_pin = EXCLUDED.nc_pin,
            object_id = EXCLUDED.object_id,
            geom = EXCLUDED.geom
        """
    )
    for batch in _chunked(parcels):
        params = [
            {
                "parcel_id": p.parcel_id,
                "nc_pin": p.nc_pin,
                "object_id": p.object_id,
                "geom_wkt": p.geom_wkt,
            }
            for p in batch
        ]
        session.execute(insert, params)
        written += len(params)
    session.commit()
    return written


def _cama_objects(batch: list[CamaRow]) -> list[StagingCama]:
    """Map CamaRows to ORM objects. Skips rows with no PID, which cannot join to geometry."""
    return [
        StagingCama(
            parcel_id=r.parcel_id,
            owner_name=r.owner_name,
            owner2_last=r.owner2_last,
            owner2_first=r.owner2_first,
            owner_mail_street=r.owner_mail_street,
            owner_mail_street2=r.owner_mail_street2,
            owner_mail_city=r.owner_mail_city,
            owner_mail_state=r.owner_mail_state,
            owner_mail_zip=r.owner_mail_zip,
            situs_address=r.situs_address,
            situs_zip=r.situs_zip,
            land_use_code=r.land_use_code,
            sale_date=r.sale_date,
            sale_price=r.sale_price,
            deed_book=r.deed_book,
            deed_page=r.deed_page,
            assessed_value=r.assessed_value,
            heated_sqft=r.heated_sqft,
            year_built=r.year_built,
        )
        for r in batch
        if r.parcel_id  # skip rows with no PID — they can't join to geometry
    ]


def load_cama(session: Session, rows: Iterable[CamaRow]) -> int:
    """Replace staging_cama with the latest CAMA attribute pull. Returns rows ACTUALLY inserted.

    Owner names stored in full (public record) but only ever returned masked by the API (§6).

    CONDOS / MULTI-UNIT PARCELS (BUG #3): the real CAMA source returns MULTIPLE rows per PID —
    one owner per condo/unit sharing a single 8-char PID (e.g. '07321C99'). staging_cama uses a
    SURROGATE `id` PK (see models.StagingCama), NOT parcel_id, so every unit's owner is preserved
    instead of collapsing to one owner per PID and silently dropping co-owners. Those extra
    owners are precisely the multi-owner signal this tool surfaces, so preserving them matters.

    Returns the count of rows actually written (rows with a blank PID are skipped because they
    cannot join to geometry), NOT the raw batch length — so the caller's log reflects reality.
    """
    session.execute(text("TRUNCATE TABLE staging_cama"))
    written = 0
    for batch in _chunked(rows):
        objects = _cama_objects(batch)
        session.bulk_save_objects(objects)
        written += len(objects)
    session.commit()
    return written


def load_cama_delta(session: Session, rows: Iterable[CamaRow]) -> int:
    """Merge a partial CAMA pull into staging_cama. Returns rows inserted.

    Unlike load_cama this never truncates: it replaces rows only for the PIDs present in `rows`
    and leaves every other parcel alone. `rows` must hold EVERY unit of each PID it mentions
    (CamaClient.iter_delta guarantees this), because staging_cama has no per-unit key to match on.

    A PID's rows can span two batches, so each PID is deleted only the first time it appears.
    Everything commits together: if the pull fails midway, the previous data stays intact.
    """
    replaced: set[str] = set()
    written = 0
    for batch in _chunked(rows):
        objects = _cama_objects(batch)
        new_pids = {o.parcel_id for o in objects} - replaced
        if new_pids:
            session.execute(delete(StagingCama).where(StagingCama.parcel_id.in_(new_pids)))
            replaced |= new_pids
        session.bulk_save_objects(objects)
        written += len(objects)
    session.commit()
    return written


def load_deeds(session: Session, records: Iterable[DeedRecord]) -> int:
    """Append/replace staging_deed from the bulk export. Returns row count.

    v2: deeds are deferred for v1. This is wired so the file-drop path works the moment a
    sample export exists, but the v1 pipeline never calls it. Grantor/grantee are PII —
    masked at the API layer.
    """
    session.execute(text("TRUNCATE TABLE staging_deed"))
    written = 0
    for batch in _chunked(records):
        session.bulk_save_objects(
            [
                StagingDeed(
                    grantor=d.grantor,
                    grantee=d.grantee,
                    doc_type=d.doc_type,
                    book=d.book,
                    page=d.page,
                    record_date=d.record_date,
                    consideration=d.consideration,
                    parcel_id=d.parcel_id,
                )
                for d in batch
            ]
        )
        written += len(batch)
    session.commit()
    return written
