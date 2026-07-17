"""API route behavior: masking default-on, per-row reveal, aggregate-first, no bulk unmask.

Uses in-memory SQLite with hand-built derived tables so the non-geometry routes run without
Postgres/PostGIS. (The /api/parcels/geo route needs PostGIS ST_AsGeoJSON and is covered by the
integration test.) This proves the PII posture (handoff §6, D7) is enforced server-side.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from mecklenburg_housing.api.app import create_app
from mecklenburg_housing.resolve.owner_id import owner_id_for_fingerprint

# The OPAQUE ownerId hashes (BUG #6) the API now serves for the two seeded raw fingerprints. The
# client only ever sees / echoes these; the raw "fpA" / "fpB" fingerprints stay server-side.
OID_A = owner_id_for_fingerprint("fpA")
OID_B = owner_id_for_fingerprint("fpB")


@pytest.fixture
def client(config):  # type: ignore[no-untyped-def]
    # StaticPool keeps a single shared in-memory DB across connections (sessions).
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE owner (fingerprint TEXT PRIMARY KEY, owner_id TEXT, "
                "normalized_name TEXT, entity_type TEXT)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE multi_home_flag (fingerprint TEXT PRIMARY KEY, tier TEXT, "
                "parcel_count INT, total_assessed_value REAL, geographic_spread INT)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE recent_mover_flag (id INTEGER PRIMARY KEY, fingerprint TEXT, "
                "parcel_id TEXT, recent_sale DATE, years_since_sale REAL, is_recent BOOLEAN)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE trend_bucket (id INTEGER PRIMARY KEY, area TEXT, period TEXT, "
                "metric TEXT, value REAL, sample_size INT)"
            )
        )
        conn.execute(
            text("INSERT INTO owner VALUES ('fpA', :oid_a, 'SMITH JOHN','INDIVIDUAL'), "
                 "('fpB', :oid_b, 'ACME PROPERTIES LLC','ENTITY')"),
            {"oid_a": OID_A, "oid_b": OID_B},
        )
        conn.execute(
            text(
                "INSERT INTO multi_home_flag VALUES ('fpA','3-5',3,900000.0,2), "
                "('fpB','6+',6,5000000.0,4)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO recent_mover_flag VALUES "
                "(1,'fpA','p1','2025-06-01',1.1,1), "
                "(2,'fpA','p2','2010-01-01',16.5,0)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO trend_bucket VALUES "
                "(1,'28202','2026-03','sales_volume',10,10), "
                "(2,'28202','2026-03','velocity',2,10)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE turnover_forecast (area TEXT PRIMARY KEY, parcel_base INT, "
                "observed_annual_rate REAL, baseline_annual_rate REAL, "
                "projected_annual_rate REAL, projected_sales REAL, sample_size INT)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO turnover_forecast VALUES "
                "('28202',500,0.10,0.06,0.08,40.0,500), "
                "('28203',300,0.05,0.05,0.05,15.0,300)"
            )
        )
        # owner_parcel backs the area-filtered tenure histogram JOIN (situs_zip per parcel). Batch
        # creates it as a raw derived table; here we seed the columns the endpoint's JOIN reads.
        conn.execute(
            text(
                "CREATE TABLE owner_parcel (fingerprint TEXT, parcel_id TEXT, situs_zip TEXT)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO owner_parcel VALUES "
                "('fpA','p1','28203'), ('fpA','p2','28202')"
            )
        )
    sessions = sessionmaker(bind=engine, future=True)
    return TestClient(create_app(sessions, config))


def test_health(client: TestClient) -> None:
    assert client.get("/api/health").json() == {"status": "ok"}


def test_disclaimer_covers_launch_requirements(client: TestClient) -> None:
    """Legal review H5 / M1: the disclaimer adds derived-aggregation, acceptable-use, FCRA,
    error-possibility, and takedown lines on top of the county no-warranty language."""
    disc = client.get("/api/trends").json()["disclaimer"].upper()
    assert "DERIVED" in disc  # not the official record
    assert "NO WARRANTY" in disc or "AS-IS" in disc  # county no-warranty language kept
    assert "HARASS" in disc  # acceptable-use / anti-harassment
    assert "FCRA" in disc or "FAIR CREDIT REPORTING ACT" in disc  # FCRA line
    assert "ERROR" in disc  # individuals may appear in error
    assert "TAKEDOWN" in disc or "OPT-OUT" in disc  # takedown/opt-out contact
    assert "15C" in disc  # NC Address Confidentiality Program reference


def test_trends_shape_is_buckets_accumulation_areas(client: TestClient) -> None:
    body = client.get("/api/trends?metric=sales_volume").json()
    # Canonical shape: {buckets, accumulation, areas} (+ disclaimer).
    assert set(body) >= {"buckets", "accumulation", "areas"}
    assert body["buckets"][0]["value"] == 10
    # camelCase + areaKind on every bucket.
    assert body["buckets"][0]["sampleSize"] == 10
    assert body["buckets"][0]["areaKind"] == "zip"
    assert body["areas"] == ["28202"]
    # v1 defers deeds, so accumulation flow is empty (not a proxy).
    assert body["accumulation"] == []
    assert "disclaimer" in body


def test_multi_masks_by_default_and_is_aggregate_first(client: TestClient) -> None:
    body = client.get("/api/owners/multi").json()
    # Aggregate summary present and leads.
    assert body["summary"]["by_tier"]["3-5"] == 1
    # INDIVIDUAL-only by default (LLC excluded).
    assert {o["entityType"] for o in body["owners"]} == {"INDIVIDUAL"}
    # Name masked, exposed under the canonical ownerMasked/ownerId keys.
    row = body["owners"][0]
    assert "█" in row["ownerMasked"]
    # ownerId is the OPAQUE hash, NOT the raw fingerprint (BUG #6).
    assert row["ownerId"] == OID_A
    assert row["ownerId"] != "fpA"
    assert row["parcelCount"] == 3


def test_multi_include_entities_flag(client: TestClient) -> None:
    body = client.get("/api/owners/multi?include_entities=true").json()
    types = {o["entityType"] for o in body["owners"]}
    assert "ENTITY" in types


def test_multi_never_reveals_names(client: TestClient) -> None:
    # There is no reveal query param on the list route; names are always masked here.
    body = client.get("/api/owners/multi").json()
    assert all("█" in o["ownerMasked"] for o in body["owners"])


def test_single_row_reveal_returns_exactly_one_name(client: TestClient) -> None:
    # Reveal is keyed by the opaque ownerId hash the client holds, not the raw fingerprint.
    body = client.post(f"/api/owners/{OID_A}/reveal").json()
    assert body == {"ownerId": OID_A, "ownerFull": "SMITH JOHN"}


def test_reveal_by_raw_fingerprint_is_404(client: TestClient) -> None:
    # Defense-in-depth (BUG #6): even if someone learned the raw fingerprint, it is NOT a valid
    # reveal key — only the opaque hash resolves. This makes the hash the sole reveal handle.
    assert client.post("/api/owners/fpA/reveal").status_code == 404


def test_reveal_unknown_owner_is_404(client: TestClient) -> None:
    assert client.post("/api/owners/nope/reveal").status_code == 404


def test_movers_shape_and_method_note(client: TestClient) -> None:
    body = client.get("/api/owners/movers").json()
    assert "v1 proxy" in body["method_note"]
    assert "NOT hold-time" in body["method_note"]
    # One row per owner (fpA aggregated across its two parcels), canonical camelCase keys.
    row = next(m for m in body["movers"] if m["ownerId"] == OID_A)
    assert "█" in row["ownerMasked"]
    assert row["entityType"] == "INDIVIDUAL"
    assert row["flagged"] is True
    assert row["recentSaleCount"] == 1
    assert row["yearsSinceLastSale"] == 1.1
    # Last-sale MONTH is exposed so the UI shows a real date instead of a rounded "0.0 yr". fpA's most
    # recent sale across its two parcels is 2025-06-01 (MAX of 2025-06-01, 2010-01-01), coarsened to
    # month on the wire (data minimization) -> "2025-06". Exact day is intentionally NOT exposed.
    assert row["lastSaleMonth"] == "2025-06"
    # No v2-only field leaks into the v1 payload.
    assert "medianHoldYears" not in row


def test_turnover_is_aggregate_only(client: TestClient) -> None:
    """/api/trends/turnover is the mission-aligned prediction surface: a per-AREA rate + a tenure
    histogram, explicitly labeled aggregate — NEVER a per-person move prediction (C3)."""
    body = client.get("/api/trends/turnover").json()
    assert set(body) >= {"forecast", "tenure", "areas", "method_note", "disclaimer"}
    # method_note must disclaim per-individual prediction and the ML framing.
    note = body["method_note"].upper()
    assert "AGGREGATE" in note
    assert "NOT" in note and "INDIVIDUAL" in note
    # Forecast rows are per-area, camelCased, sorted by projected rate desc. No owner identity fields.
    fc = body["forecast"]
    assert [r["area"] for r in fc] == ["28202", "28203"]  # 0.08 before 0.05
    assert fc[0]["projectedAnnualRate"] == 0.08
    assert fc[0]["areaKind"] == "zip"
    assert all("ownerId" not in r and "ownerMasked" not in r for r in fc)
    # Tenure histogram: counts the two seeded recent_mover_flag rows (years 1.1 and 16.5) into bands.
    tenure = {b["label"]: b["count"] for b in body["tenure"]}
    assert tenure["1-3 yr"] == 1  # the 1.1-yr sale
    assert tenure["10+ yr"] == 1  # the 16.5-yr sale
    assert sum(b["count"] for b in body["tenure"]) == 2  # every non-negative row is binned once


def test_turnover_area_filter(client: TestClient) -> None:
    body = client.get("/api/trends/turnover?area=28203").json()
    # Forecast filtered to the one area.
    assert [r["area"] for r in body["forecast"]] == ["28203"]
    # Tenure histogram is also scoped to that ZIP (via the owner_parcel JOIN): only fpA/p1 (1.1 yr)
    # sits in 28203, so exactly one home lands in the 1-3 yr band and the 16.5-yr p2 (28202) is out.
    tenure = {b["label"]: b["count"] for b in body["tenure"]}
    assert tenure["1-3 yr"] == 1
    assert sum(b["count"] for b in body["tenure"]) == 1


def test_turnover_below_floor_area_suppresses_both_halves(client: TestClient) -> None:
    """Small-cell parity (principal-engineer-critic + legal): a ZIP that did NOT clear the forecast
    floor (absent from turnover_forecast) must return an empty forecast AND empty tenure — the
    tenure half must not leak a per-ZIP count histogram the forecast half refuses to serve."""
    body = client.get("/api/trends/turnover?area=99999").json()
    assert body["forecast"] == []
    assert body["tenure"] == []  # NOT a populated histogram for the suppressed ZIP


def test_page_limit_capped(client: TestClient) -> None:
    # limit above _MAX_PAGE is rejected (privacy guard, not an engagement lever).
    resp = client.get("/api/owners/multi?limit=99999")
    assert resp.status_code == 422


# --- R5: a negative years_since_sale (future-dated bad row) never tops the movers list ----


@pytest.fixture
def client_with_future_row(config):  # type: ignore[no-untyped-def]
    """Seed a mover whose only sale is FUTURE-dated (years_since_sale < 0).

    The endpoint orders by yearsSinceLastSale ASC, so a negative row would sort to the top of
    "most recent movers". The SQL guard (`years_since_sale >= 0`) must keep it off the list.
    """
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE owner (fingerprint TEXT PRIMARY KEY, owner_id TEXT, "
                "normalized_name TEXT, entity_type TEXT)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE recent_mover_flag (id INTEGER PRIMARY KEY, fingerprint TEXT, "
                "parcel_id TEXT, recent_sale DATE, years_since_sale REAL, is_recent BOOLEAN)"
            )
        )
        conn.execute(
            text("INSERT INTO owner VALUES ('fpA', :a, 'SMITH JOHN','INDIVIDUAL'), "
                 "('fpBad', :b, 'BADROW OWNER','INDIVIDUAL')"),
            {"a": OID_A, "b": owner_id_for_fingerprint("fpBad")},
        )
        conn.execute(
            text(
                "INSERT INTO recent_mover_flag VALUES "
                "(1,'fpA','p1','2025-06-01',1.1,1), "        # valid recent mover
                "(2,'fpBad','pX','2030-01-01',-3.5,1)"       # future-dated: years < 0
            )
        )
    sessions = sessionmaker(bind=engine, future=True)
    return TestClient(create_app(sessions, config))


def test_movers_excludes_negative_years_row(client_with_future_row: TestClient) -> None:
    body = client_with_future_row.get("/api/owners/movers").json()
    ids = [m["ownerId"] for m in body["movers"]]
    assert owner_id_for_fingerprint("fpBad") not in ids  # negative-years row is filtered out
    assert OID_A in ids
    # No served mover has a negative yearsSinceLastSale.
    assert all(m["yearsSinceLastSale"] >= 0 for m in body["movers"])


# --- M3: small-cell read guard on /api/trends --------------------------------------------


@pytest.fixture
def client_with_small_bucket(config):  # type: ignore[no-untyped-def]
    """Same fixture data as `client`, but with an EXTRA sub-threshold trend bucket added.

    min_sales_per_bucket is 5 (config.yaml); this adds a bucket with sample_size=2 that must
    NEVER appear on the wire, proving the read-side guard (not just the write-side).
    """
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE trend_bucket (id INTEGER PRIMARY KEY, area TEXT, period TEXT, "
                "metric TEXT, value REAL, sample_size INT)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO trend_bucket VALUES "
                "(1,'28202','2026-03','sales_volume',10,10), "   # ok (>= 5)
                "(2,'28203','2026-03','sales_volume',2,2)"       # sub-threshold — must be hidden
            )
        )
    sessions = sessionmaker(bind=engine, future=True)
    return TestClient(create_app(sessions, config))


def test_trends_never_serves_sub_threshold_bucket(client_with_small_bucket: TestClient) -> None:
    body = client_with_small_bucket.get("/api/trends").json()
    # The sub-threshold bucket (sampleSize 2) is absent; every served bucket clears the floor.
    assert all(b["sampleSize"] >= 5 for b in body["buckets"])
    assert "28203" not in body["areas"]
    assert {b["area"] for b in body["buckets"]} == {"28202"}


# --- M2: no route ever returns a raw owner mailing address -------------------------------


def test_no_route_returns_owner_mailing_address(client: TestClient) -> None:
    """Invariant: no API payload carries a raw mailing address (only masked name + aggregates).

    The reveal route returns a full NAME by design (that is its single, gated purpose), but never
    a mailing address. Every other route returns masked names + aggregates. We assert no known
    address-shaped key surfaces on any owner-bearing payload.
    """
    address_keys = {
        "ownerMailStreet",
        "owner_mail_street",
        "mailingAddress",
        "mailAddress",
        "situsAddress",
        "address",
        "normalizedMailing",
    }
    payloads = [
        client.get("/api/owners/multi").json(),
        client.get("/api/owners/multi?include_entities=true").json(),
        client.get("/api/owners/movers").json(),
        client.get("/api/trends").json(),
        client.post(f"/api/owners/{OID_A}/reveal").json(),
    ]

    def _keys(obj: object) -> set[str]:
        found: set[str] = set()
        if isinstance(obj, dict):
            found |= set(obj.keys())
            for v in obj.values():
                found |= _keys(v)
        elif isinstance(obj, list):
            for v in obj:
                found |= _keys(v)
        return found

    for body in payloads:
        assert not (_keys(body) & address_keys), f"address key leaked in {body}"


# --- BUG #6: ownerId is an opaque hash; raw name/address/fingerprint never leaks -----------


def _seed_owner_with_pii(config, tmp_path):  # type: ignore[no-untyped-def]
    """Seed an owner whose RAW fingerprint contains a real name + mailing address.

    Mirrors the exact leak from the live run: the fingerprint was the '|'-delimited
    "EARING JAKE|804 GREENLEAF AVE|CHARLOTTE|NC|28202" string, and ownerId used to echo it raw.
    """
    from mecklenburg_housing.resolve.owner_id import owner_id_for_fingerprint

    raw_fp = "EARING JAKE|804 GREENLEAF AVE|CHARLOTTE|NC|28202"
    oid = owner_id_for_fingerprint(raw_fp)
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE owner (fingerprint TEXT PRIMARY KEY, owner_id TEXT, "
                "normalized_name TEXT, entity_type TEXT)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE multi_home_flag (fingerprint TEXT PRIMARY KEY, tier TEXT, "
                "parcel_count INT, total_assessed_value REAL, geographic_spread INT)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE recent_mover_flag (id INTEGER PRIMARY KEY, fingerprint TEXT, "
                "parcel_id TEXT, recent_sale DATE, years_since_sale REAL, is_recent BOOLEAN)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE trend_bucket (id INTEGER PRIMARY KEY, area TEXT, period TEXT, "
                "metric TEXT, value REAL, sample_size INT)"
            )
        )
        conn.execute(
            text("INSERT INTO owner VALUES (:fp, :oid, 'EARING JAKE', 'INDIVIDUAL')"),
            {"fp": raw_fp, "oid": oid},
        )
        conn.execute(
            text("INSERT INTO multi_home_flag VALUES (:fp,'3-5',3,900000.0,2)"),
            {"fp": raw_fp},
        )
        conn.execute(
            text("INSERT INTO recent_mover_flag VALUES (1, :fp, 'p1','2025-06-01',1.1,1)"),
            {"fp": raw_fp},
        )
    sessions = sessionmaker(bind=engine, future=True)
    return TestClient(create_app(sessions, config)), raw_fp, oid


def test_ownerid_is_opaque_hash_not_raw_fingerprint(config, tmp_path) -> None:  # type: ignore[no-untyped-def]
    """The list routes' ownerId is the opaque hash, and it resolves via reveal."""
    client, _raw_fp, oid = _seed_owner_with_pii(config, tmp_path)
    row = client.get("/api/owners/multi").json()["owners"][0]
    assert row["ownerId"] == oid
    # The hash does not contain the raw name, address, or the '|'-delimited fingerprint.
    assert "|" not in row["ownerId"]
    assert "EARING" not in row["ownerId"]
    assert "GREENLEAF" not in row["ownerId"]
    # The opaque hash still round-trips to the one name via the single-row reveal.
    revealed = client.post(f"/api/owners/{oid}/reveal").json()
    assert revealed == {"ownerId": oid, "ownerFull": "EARING JAKE"}


def test_no_response_field_contains_raw_name_address_or_fingerprint(config, tmp_path) -> None:  # type: ignore[no-untyped-def]
    """BUG #6 core assertion: the raw name, mailing address, or '|'-delimited fingerprint must
    NEVER appear anywhere in any list/aggregate payload (mask-by-default). The reveal route is the
    single sanctioned name-disclosure path and is excluded here on purpose."""
    client, raw_fp, _oid = _seed_owner_with_pii(config, tmp_path)

    def _blob(obj: object) -> str:
        return str(obj)

    forbidden = [
        raw_fp,                       # the full '|'-delimited fingerprint
        "804 GREENLEAF AVE",          # the raw mailing street
        "EARING JAKE|",               # any '|'-joined fingerprint fragment
        "|CHARLOTTE|NC|28202",        # the mailing tail of the fingerprint
    ]
    payloads = [
        client.get("/api/owners/multi").json(),
        client.get("/api/owners/multi?include_entities=true").json(),
        client.get("/api/owners/movers").json(),
        client.get("/api/trends").json(),
    ]
    for body in payloads:
        blob = _blob(body)
        for needle in forbidden:
            assert needle not in blob, f"raw PII '{needle}' leaked in payload {body}"
        # Masked name only: the unmasked surname must not appear on a list payload.
        assert "EARING JAKE" not in blob


# --- C3: no reverse-search-by-person; no per-person parcel dossier -----------------------


def test_multi_takes_no_name_or_fingerprint_search_param(client: TestClient) -> None:
    # A name/fingerprint SEARCH param must not exist. FastAPI ignores unknown query params, so
    # passing one must not change the result set (no hidden lookup-by-person surface).
    baseline = client.get("/api/owners/multi").json()["owners"]
    for param in ("name=SMITH", "owner=SMITH", "fingerprint=fpA", "ownerId=fpA", "q=SMITH"):
        body = client.get(f"/api/owners/multi?{param}").json()
        assert body["owners"] == baseline


def test_multi_row_has_no_parcel_enumeration(client: TestClient) -> None:
    # Per-owner rows carry aggregate stats only — never a parcel list / per-parcel dossier.
    row = client.get("/api/owners/multi").json()["owners"][0]
    forbidden = {"parcelIds", "parcel_ids", "parcels", "parcelList"}
    assert not (set(row.keys()) & forbidden)
    # The minimal aggregate contract is present.
    assert {"ownerId", "ownerMasked", "tier", "parcelCount"} <= set(row.keys())


# --- H2: reveal audit logging ------------------------------------------------------------


def test_reveal_emits_audit_event(client: TestClient) -> None:
    """Every reveal logs a structured `reveal.audit` event with owner_id + client + outcome.

    Uses structlog's supported capture_logs so the audit event is inspectable. The RAW name must
    NOT appear in the audit trail (only the opaque ownerId).
    """
    from structlog.testing import capture_logs

    with capture_logs() as logs:
        resp = client.post(f"/api/owners/{OID_A}/reveal")
    assert resp.status_code == 200

    audit = [e for e in logs if e.get("event") == "reveal.audit"]
    assert audit, "expected a reveal.audit event"
    ev = audit[-1]
    assert ev["owner_id"] == OID_A
    assert ev["outcome"] == "revealed"
    assert "client" in ev
    # The audit trail must not carry the raw name.
    assert "SMITH JOHN" not in str(ev)


def test_reveal_audit_logs_denied_attempt_on_unknown(client: TestClient) -> None:
    from structlog.testing import capture_logs

    with capture_logs() as logs:
        assert client.post("/api/owners/nope/reveal").status_code == 404
    audit = [e for e in logs if e.get("event") == "reveal.audit"]
    assert audit and audit[-1]["outcome"] == "not_found"


# --- BUG #7: CORS is enabled for the configured frontend origin --------------------------


def test_cors_allows_configured_frontend_origin(client: TestClient) -> None:
    # A cross-origin GET from the configured frontend origin gets an allow-origin header back.
    resp = client.get("/api/health", headers={"Origin": "http://localhost:3000"})
    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:3000"


def test_cors_preflight_is_answered(client: TestClient) -> None:
    # The browser's preflight OPTIONS for the reveal POST is answered with the allowed origin.
    resp = client.options(
        "/api/owners/abc/reveal",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert resp.status_code in (200, 204)
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:3000"
