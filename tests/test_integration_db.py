"""End-to-end batch pipeline against a real Postgres/PostGIS.

Opt-in: requires MECK_DATABASE_URL pointing at a Postgres with PostGIS. Skips otherwise.
Run with `pytest -m integration`. Exercises: load_cama -> resolve_owners -> compute_analytics
-> API reads (masked). Uses a tiny in-memory fixture, not the live county service, so it is
deterministic and fast.
"""

from __future__ import annotations

import os
from datetime import date

import pytest

pytestmark = pytest.mark.integration

_DB_URL = os.environ.get("MECK_DATABASE_URL")
_SKIP = pytest.mark.skipif(not _DB_URL, reason="MECK_DATABASE_URL not set")

RESIDENTIAL = ["SINGLE FAMILY RESIDENTIAL", "CONDOMINIUM"]


def _cama_rows():  # type: ignore[no-untyped-def]
    from mecklenburg_housing.types import CamaRow

    def row(pid: str, owner: str, street: str, use: str, sale: date | None, val: float):  # type: ignore[no-untyped-def]
        return CamaRow(
            parcel_id=pid,
            owner_name=owner,
            owner2_last=None,
            owner2_first=None,
            owner_mail_street=street,
            owner_mail_street2=None,
            owner_mail_city="CHARLOTTE",
            owner_mail_state="NC",
            owner_mail_zip="28202",
            # Real situs strings end "... NC" with NO ZIP (BUG #4); the situs ZIP comes from the
            # MasterAddress join, modeled here by the explicit situs_zip below.
            situs_address=f"{pid} SOME RD CHARLOTTE NC",
            situs_zip=f"2820{pid[-1]}",
            land_use_code=use,
            sale_date=sale,
            sale_price=val,
            deed_book=None,
            deed_page=None,
            assessed_value=val,
            heated_sqft=None,
            year_built=None,
        )

    # Owner A holds 3 residential parcels (tier 3-5); one sold recently.
    # Owner B (an LLC) holds 5 — must be excluded (entity, not individual).
    return [
        row("p1", "SMITH JOHN", "1 MAIN ST", "SINGLE FAMILY RESIDENTIAL", date(2025, 6, 1), 300000),
        row("p2", "SMITH JOHN", "1 MAIN ST", "CONDOMINIUM", date(2010, 1, 1), 200000),
        row("p3", "JOHN SMITH", "1 MAIN ST", "SINGLE FAMILY RESIDENTIAL", date(2005, 1, 1), 250000),
        row("p4", "ACME PROPERTIES LLC", "9 CORP DR", "SINGLE FAMILY RESIDENTIAL", None, 999999),
    ]


@_SKIP
def test_full_batch_pipeline_and_api(config) -> None:  # type: ignore[no-untyped-def]
    from mecklenburg_housing.api.app import create_app
    from mecklenburg_housing.batch import compute_analytics, resolve_owners
    from mecklenburg_housing.db.engine import make_engine, make_session_factory
    from mecklenburg_housing.db.load_postgres import load_cama
    from mecklenburg_housing.db.schema import create_all, enable_postgis

    engine = make_engine(_DB_URL)
    enable_postgis(engine)
    create_all(engine)
    sessions = make_session_factory(engine)

    with sessions() as s:
        load_cama(s, _cama_rows())
        resolve_owners(s, config)
        counts = compute_analytics(s, config, RESIDENTIAL, as_of=date(2026, 7, 15))

    # SMITH JOHN owns 3 residential parcels -> one multi-home flag (tier 3-5).
    assert counts["multi_home_flag"] == 1

    from fastapi.testclient import TestClient

    client = TestClient(create_app(sessions, config))

    multi = client.get("/api/owners/multi").json()
    assert multi["summary"]["by_tier"].get("3-5") == 1
    # LLC excluded by default (INDIVIDUAL-only).
    assert all(o["entityType"] == "INDIVIDUAL" for o in multi["owners"])
    # Names masked by default.
    assert "█" in multi["owners"][0]["ownerMasked"]

    # Single-row reveal returns the real name for that fingerprint only (one owner per request).
    owner_id = multi["owners"][0]["ownerId"]
    revealed = client.post(f"/api/owners/{owner_id}/reveal").json()
    assert revealed["ownerId"] == owner_id
    assert "█" not in revealed["ownerFull"]

    movers = client.get("/api/owners/movers").json()
    assert "v1 proxy" in movers["method_note"]


@_SKIP
def test_delta_load_merges_instead_of_wiping(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from dataclasses import replace

    from sqlalchemy import text

    from mecklenburg_housing.db import load_postgres
    from mecklenburg_housing.db.engine import make_engine, make_session_factory
    from mecklenburg_housing.db.schema import create_all, enable_postgis

    engine = make_engine(_DB_URL)
    enable_postgis(engine)
    create_all(engine)
    base = _cama_rows()
    condo = [replace(base[1], parcel_id="c1", owner_name=n) for n in ("UNIT A", "UNIT B")]
    changed = [replace(condo[0], owner_name="NEW BUYER"), condo[1]]
    # Batch size 1 forces the condo's two rows into separate batches.
    monkeypatch.setattr(load_postgres, "_chunked", lambda rows: ([r] for r in rows))

    with make_session_factory(engine)() as s:
        load_postgres.load_cama(s, base + condo)
        assert load_postgres.load_cama_delta(s, changed) == 2
        owners = s.execute(
            text("SELECT owner_name FROM staging_cama WHERE parcel_id = 'c1' ORDER BY 1")
        ).scalars()
        assert list(owners) == ["NEW BUYER", "UNIT B"]
        # Every parcel that was not in the delta is still there.
        assert s.execute(text("SELECT count(*) FROM staging_cama")).scalar() == len(base) + 2


@_SKIP
def test_batch_counts_co_owned_sales_once(config) -> None:  # type: ignore[no-untyped-def]
    from dataclasses import replace

    from sqlalchemy import text

    from mecklenburg_housing.batch import compute_analytics, resolve_owners
    from mecklenburg_housing.db.engine import make_engine, make_session_factory
    from mecklenburg_housing.db.load_postgres import load_cama
    from mecklenburg_housing.db.schema import create_all, enable_postgis

    engine = make_engine(_DB_URL)
    enable_postgis(engine)
    create_all(engine)
    home = replace(_cama_rows()[0], situs_zip="28202")
    couples = [
        replace(home, parcel_id=f"h{i}", owner_name=f"FAMILY{i} JOHN & JANE") for i in range(5)
    ]
    with make_session_factory(engine)() as s:
        load_cama(s, couples)
        resolve_owners(s, config)
        compute_analytics(s, config, RESIDENTIAL, as_of=date(2026, 7, 15))
        volume = s.execute(
            text("SELECT value FROM trend_bucket WHERE metric = 'sales_volume'")
        ).scalar()
    assert volume == 5
