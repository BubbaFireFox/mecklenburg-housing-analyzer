"""Suppression layer (legal review C2): opt-out / takedown removal.

Covers BOTH enforcement points:
  - the serving boundary (filter_* used by api/app.py routes), and
  - batch time (apply_to_derived_tables deleting analytics inputs).

Uses in-memory SQLite for the batch-time test (mirrors test_api's approach) so it needs no
Postgres. The serving-boundary tests spin up the real app with a suppression file so the whole
path — config -> load -> filter -> response — is exercised end to end.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from mecklenburg_housing.api import suppression as supp
from mecklenburg_housing.api.app import create_app
from mecklenburg_housing.api.suppression import (
    InvalidSuppressionFingerprint,
    validate_fingerprint,
)
from mecklenburg_housing.config import SuppressionConfig
from mecklenburg_housing.resolve.owner_id import owner_id_for_fingerprint

# Opaque ownerId hashes (BUG #6). A takedown references the ownerId a user copied from an API
# row, which is now the HASH — so suppression entries and reveal calls use these, not "fpA"/"fpB".
OID_A = owner_id_for_fingerprint("fpA")
OID_B = owner_id_for_fingerprint("fpB")


def _seed_engine():  # type: ignore[no-untyped-def]
    """In-memory SQLite with the owner/flag/mover tables the API + batch suppression touch."""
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
            text(
                "CREATE TABLE owner_parcel (fingerprint TEXT, parcel_id TEXT, "
                "PRIMARY KEY (fingerprint, parcel_id))"
            )
        )
        conn.execute(
            text("CREATE TABLE staging_parcel (parcel_id TEXT PRIMARY KEY, geom TEXT)")
        )
        conn.execute(
            text("INSERT INTO owner VALUES ('fpA', :oid_a, 'SMITH JOHN','INDIVIDUAL'), "
                 "('fpB', :oid_b, 'DOE JANE','INDIVIDUAL')"),
            {"oid_a": OID_A, "oid_b": OID_B},
        )
        conn.execute(
            text(
                "INSERT INTO multi_home_flag VALUES ('fpA','3-5',3,900000.0,2), "
                "('fpB','2',2,300000.0,1)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO recent_mover_flag VALUES "
                "(1,'fpA','p1','2025-06-01',1.1,1), (2,'fpB','p9','2025-05-01',1.2,1)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO owner_parcel VALUES ('fpA','p1'),('fpA','p2'),('fpB','p9')"
            )
        )
        conn.execute(
            text("INSERT INTO staging_parcel VALUES ('p1','g'),('p2','g'),('p9','g')")
        )
    return engine


def _write_suppression(tmp_path: Path, entries: list[dict[str, str]]) -> Path:
    """Write a config dir containing suppression.yaml with the given entries."""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "suppression.yaml").write_text(
        yaml.safe_dump({"suppressed": entries}), encoding="utf-8"
    )
    return cfg_dir


# --- serving-boundary: owner fingerprint ---------------------------------------------------


def test_suppressed_owner_absent_from_multi(config, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    # Suppress by the OPAQUE ownerId hash (what a user copies from an API row), not the raw fp.
    cfg_dir = _write_suppression(tmp_path, [{"fingerprint": OID_A}])
    sessions = sessionmaker(bind=_seed_engine(), future=True)
    client = TestClient(create_app(sessions, config, config_dir=cfg_dir))
    body = client.get("/api/owners/multi").json()
    ids = {o["ownerId"] for o in body["owners"]}
    assert OID_A not in ids  # suppressed owner is gone
    assert OID_B in ids  # non-suppressed owner remains


def test_suppressed_owner_absent_from_movers(config, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    cfg_dir = _write_suppression(tmp_path, [{"fingerprint": OID_A}])
    sessions = sessionmaker(bind=_seed_engine(), future=True)
    client = TestClient(create_app(sessions, config, config_dir=cfg_dir))
    body = client.get("/api/owners/movers").json()
    ids = {m["ownerId"] for m in body["movers"]}
    assert OID_A not in ids
    assert OID_B in ids


def test_suppressed_owner_is_not_revealable(config, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    # Reveal is the only PII path — a suppressed owner must 404 (like unknown), never reveal.
    cfg_dir = _write_suppression(tmp_path, [{"fingerprint": OID_A}])
    sessions = sessionmaker(bind=_seed_engine(), future=True)
    client = TestClient(create_app(sessions, config, config_dir=cfg_dir))
    assert client.post(f"/api/owners/{OID_A}/reveal").status_code == 404
    # Sanity: a non-suppressed owner still reveals.
    assert client.post(f"/api/owners/{OID_B}/reveal").status_code == 200


# --- serving-boundary: parcel PID (map features) -------------------------------------------


def test_suppressed_parcel_dropped_from_features() -> None:
    suppressed = supp.SuppressionSet(parcel_ids=frozenset({"03120630"}))
    features = [
        {"type": "Feature", "properties": {"parcelId": "03120630"}},
        {"type": "Feature", "properties": {"parcelId": "16508192"}},
    ]
    out = supp.filter_features(features, suppressed)
    pids = {f["properties"]["parcelId"] for f in out}
    assert pids == {"16508192"}  # the suppressed PID's feature is removed


def test_empty_suppression_is_noop() -> None:
    empty = supp.SuppressionSet()
    rows = [{"ownerId": "fpA"}, {"ownerId": "fpB"}]
    assert supp.filter_owner_rows(rows, empty) == rows
    assert not empty  # falsy so callers can shortcut


# --- batch time: apply_to_derived_tables ---------------------------------------------------


def test_batch_deletes_suppressed_fingerprint() -> None:
    # A suppression entry carries the OPAQUE ownerId hash (BUG #6). Batch deletion resolves the
    # hash -> fingerprint via the owner table to purge both the owner row and its owner_parcel edges.
    engine = _seed_engine()
    sessions = sessionmaker(bind=engine, future=True)
    suppressed = supp.SuppressionSet(fingerprints=frozenset({OID_A}))
    with sessions() as s:
        counts = supp.apply_to_derived_tables(s, suppressed)
    with engine.begin() as conn:
        owners = {r[0] for r in conn.execute(text("SELECT fingerprint FROM owner"))}
        edges = {r[0] for r in conn.execute(text("SELECT fingerprint FROM owner_parcel"))}
    assert owners == {"fpB"}  # fpA owner row deleted (matched by its owner_id hash)
    assert edges == {"fpB"}  # fpA edges deleted (resolved via owner.owner_id)
    assert counts["owner.owner_id"] == 1
    assert counts["owner_parcel.owner_id"] == 2


def test_batch_deletes_suppressed_parcel() -> None:
    engine = _seed_engine()
    sessions = sessionmaker(bind=engine, future=True)
    suppressed = supp.SuppressionSet(parcel_ids=frozenset({"p2"}))
    with sessions() as s:
        supp.apply_to_derived_tables(s, suppressed)
    with engine.begin() as conn:
        parcels = {r[0] for r in conn.execute(text("SELECT parcel_id FROM staging_parcel"))}
        edges = {
            (r[0], r[1])
            for r in conn.execute(text("SELECT fingerprint, parcel_id FROM owner_parcel"))
        }
    assert "p2" not in parcels  # geometry row deleted
    assert ("fpA", "p2") not in edges  # edge deleted; other fpA edge (p1) survives
    assert ("fpA", "p1") in edges


def test_batch_missing_table_does_not_crash() -> None:
    # A fresh DB may not have every derived table yet; suppression must skip, not wedge. Here
    # owner_parcel is absent, so its purge is skipped, but the owner row is still deleted by hash.
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE owner (fingerprint TEXT PRIMARY KEY, owner_id TEXT)"))
        conn.execute(
            text("INSERT INTO owner VALUES ('fpA', :oid)"), {"oid": OID_A}
        )
    sessions = sessionmaker(bind=engine, future=True)
    suppressed = supp.SuppressionSet(fingerprints=frozenset({OID_A}))
    with sessions() as s:
        counts = supp.apply_to_derived_tables(s, suppressed)  # owner_parcel absent -> skipped
    with engine.begin() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM owner")).scalar() == 0
    assert counts.get("owner.owner_id") == 1


# --- loader ------------------------------------------------------------------------------


def test_disabled_config_loads_empty(tmp_path: Path) -> None:
    cfg_dir = _write_suppression(tmp_path, [{"fingerprint": "fpA"}])
    disabled = SuppressionConfig(enabled=False, path="suppression.yaml")
    assert not supp.load_suppression(disabled, cfg_dir)


def test_missing_file_loads_empty(tmp_path: Path) -> None:
    cfg = SuppressionConfig(enabled=True, path="does-not-exist.yaml")
    assert not supp.load_suppression(cfg, tmp_path)


def test_bad_entries_are_skipped_not_fatal(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "suppression.yaml").write_text(
        yaml.safe_dump({"suppressed": ["not-a-mapping", {}, {"parcel_id": "p1"}]}),
        encoding="utf-8",
    )
    cfg = SuppressionConfig(enabled=True, path="suppression.yaml")
    loaded = supp.load_suppression(cfg, cfg_dir)
    assert loaded.parcel_ids == frozenset({"p1"})  # only the valid entry survives
    assert loaded.fingerprints == frozenset()


# --- B1: raw fingerprints are rejected; only the opaque ownerId hash suppresses ------------


def test_validate_rejects_raw_pipe_delimited_fingerprint() -> None:
    # A raw "NAME|ADDR|..." fingerprint is PII AND would never match the hash key. Reject loudly.
    raw = "SMITH JOHN|123 MAIN ST|CHARLOTTE|NC|28202"
    with pytest.raises(InvalidSuppressionFingerprint) as exc:
        validate_fingerprint(raw)
    # The error must name the problem clearly (not a silent no-op).
    assert "NEVER match" in str(exc.value) or "raw" in str(exc.value).lower()


@pytest.mark.parametrize(
    "bad",
    [
        "SMITH JOHN|123 MAIN ST|CHARLOTTE|NC|28202",  # raw pipe-delimited fingerprint
        "not-a-hash",                                 # wrong shape
        "ABCDEF0123456789ABCDEF0123456789",           # uppercase (hash is lowercase hex)
        "3f2a9c8b1d4e5f60718293a4b5c6d7e",            # 31 chars (too short)
        "3f2a9c8b1d4e5f60718293a4b5c6d7e88",          # 33 chars (too long)
    ],
)
def test_validate_rejects_non_hash_values(bad: str) -> None:
    with pytest.raises(InvalidSuppressionFingerprint):
        validate_fingerprint(bad)


def test_validate_accepts_the_opaque_hash() -> None:
    # The 32-hex ownerId hash a user copies from an API row is the ONLY accepted form.
    assert validate_fingerprint(OID_A) == OID_A
    assert validate_fingerprint(f"  {OID_A}  ") == OID_A  # trimmed


def test_loader_drops_raw_fingerprint_entry_loudly(tmp_path: Path) -> None:
    # A hand-edited file with a RAW fingerprint must NOT silently become a never-matching key: the
    # loader drops it (so it can't be mistaken for an active suppression) and logs an error.
    from structlog.testing import capture_logs

    cfg_dir = _write_suppression(
        tmp_path, [{"fingerprint": "SMITH JOHN|123 MAIN ST|CHARLOTTE|NC|28202"}]
    )
    cfg = SuppressionConfig(enabled=True, path="suppression.yaml")
    with capture_logs() as logs:
        loaded = supp.load_suppression(cfg, cfg_dir)
    assert loaded.fingerprints == frozenset()  # raw entry dropped, not added as a dead key
    assert any(e.get("event") == "suppression.invalid_fingerprint" for e in logs)


def test_hash_entry_actually_suppresses(config, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    # The paired positive: a valid ownerId hash entry really removes the owner from the list.
    cfg_dir = _write_suppression(tmp_path, [{"fingerprint": OID_A}])
    sessions = sessionmaker(bind=_seed_engine(), future=True)
    client = TestClient(create_app(sessions, config, config_dir=cfg_dir))
    ids = {o["ownerId"] for o in client.get("/api/owners/multi").json()["owners"]}
    assert OID_A not in ids and OID_B in ids


# --- B4: SQL-level suppression holds across pagination -------------------------------------


def _seed_many_owners(n: int):  # type: ignore[no-untyped-def]
    """Seed n individual owners in multi_home_flag with DESCENDING parcel_count.

    The list route orders by parcel_count DESC, so the owner with the SMALLEST count sorts LAST —
    it lands on a later page. Suppressing that owner proves the SQL-level filter (not a post-LIMIT
    filter) keeps it off EVERY page.
    """
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    fps = [f"fp{i}" for i in range(n)]
    oids = [owner_id_for_fingerprint(fp) for fp in fps]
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
        for i, (fp, oid) in enumerate(zip(fps, oids, strict=True)):
            conn.execute(
                text(
                    "INSERT INTO owner VALUES (:fp, :oid, :name, 'INDIVIDUAL')"
                ),
                {"fp": fp, "oid": oid, "name": f"OWNER {i}"},
            )
            conn.execute(
                text(
                    "INSERT INTO multi_home_flag VALUES (:fp,'3-5',:cnt,100.0,1)"
                ),
                {"fp": fp, "cnt": n - i},  # descending parcel_count => fp{n-1} sorts last
            )
    return engine, oids


def test_suppressed_owner_absent_on_later_page(config, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    # Suppress the LAST-sorted owner (smallest parcel_count) and page to where it WOULD appear.
    engine, oids = _seed_many_owners(6)
    last_oid = oids[-1]  # parcel_count 1, sorts to the final page
    cfg_dir = _write_suppression(tmp_path, [{"fingerprint": last_oid}])
    sessions = sessionmaker(bind=engine, future=True)
    client = TestClient(create_app(sessions, config, config_dir=cfg_dir))

    # Page with a small limit so the suppressed owner would fall on page 2+ without SQL filtering.
    seen: set[str] = set()
    for offset in (0, 2, 4, 6):
        body = client.get(f"/api/owners/multi?limit=2&offset={offset}").json()
        seen |= {o["ownerId"] for o in body["owners"]}
    assert last_oid not in seen  # never appears on ANY page
    assert len(seen) == 5  # the other five owners all appear


def test_suppressed_owner_absent_on_later_movers_page(config, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    # Same guarantee for the movers route (also SQL-filtered, grouped by owner_id).
    engine = _seed_engine()
    cfg_dir = _write_suppression(tmp_path, [{"fingerprint": OID_B}])
    sessions = sessionmaker(bind=engine, future=True)
    client = TestClient(create_app(sessions, config, config_dir=cfg_dir))
    seen: set[str] = set()
    for offset in (0, 1, 2):
        body = client.get(f"/api/owners/movers?limit=1&offset={offset}").json()
        seen |= {m["ownerId"] for m in body["movers"]}
    assert OID_B not in seen
    assert OID_A in seen


# --- B4: serving-side list reloads on a TTL (hand-edit takes effect without restart) -------


def test_suppression_state_reloads_on_ttl(tmp_path: Path) -> None:
    # A hand-edit of suppression.yaml must take effect at the serving boundary within the TTL,
    # without rebuilding the app. reload_seconds=0 in the SuppressionState forces a reload each call.
    cfg_dir = _write_suppression(tmp_path, [])  # start empty
    cfg = SuppressionConfig(enabled=True, path="suppression.yaml")
    state = supp.SuppressionState(cfg, cfg_dir, reload_seconds=0)
    assert not state.current()  # nothing suppressed yet

    # Operator hand-edits the file to add a takedown (no process restart).
    (cfg_dir / "suppression.yaml").write_text(
        yaml.safe_dump({"suppressed": [{"fingerprint": OID_A}]}), encoding="utf-8"
    )
    assert state.current().has_fingerprint(OID_A)  # picked up on the next call


def test_suppression_state_load_once_when_ttl_zero_negative(tmp_path: Path) -> None:
    # reload_seconds < 0 disables reload (load-once): a later hand-edit is NOT picked up.
    cfg_dir = _write_suppression(tmp_path, [])
    cfg = SuppressionConfig(enabled=True, path="suppression.yaml")
    state = supp.SuppressionState(cfg, cfg_dir, reload_seconds=-1)
    (cfg_dir / "suppression.yaml").write_text(
        yaml.safe_dump({"suppressed": [{"fingerprint": OID_A}]}), encoding="utf-8"
    )
    assert not state.current().has_fingerprint(OID_A)  # load-once: edit ignored


# --- R1: an owner takedown removes that owner's parcels from the map -----------------------


def test_owner_takedown_resolves_to_parcels() -> None:
    # resolve_fingerprints_to_parcels maps a suppressed ownerId hash -> the PIDs it owns, so the
    # geo route can drop those parcels even though a fingerprint takedown carries no PID.
    engine = _seed_engine()  # fpA owns p1, p2 in owner_parcel; owner.owner_id = OID_A
    sessions = sessionmaker(bind=engine, future=True)
    suppressed = supp.SuppressionSet(fingerprints=frozenset({OID_A}))
    with sessions() as s:
        pids = supp.resolve_fingerprints_to_parcels(s, suppressed)
    assert pids == frozenset({"p1", "p2"})


def test_filter_features_drops_owner_takedown_parcels() -> None:
    # The geo filter drops features for a suppressed owner's parcels (extra_parcel_ids), not only
    # explicit PID takedowns.
    empty = supp.SuppressionSet()
    features = [
        {"type": "Feature", "properties": {"parcelId": "p1"}},
        {"type": "Feature", "properties": {"parcelId": "p9"}},
    ]
    out = supp.filter_features(features, empty, extra_parcel_ids=frozenset({"p1"}))
    assert {f["properties"]["parcelId"] for f in out} == {"p9"}


# --- nit: _norm_pid zero-pads so a PID without leading zeros still matches ------------------


def test_norm_pid_zero_pads_short_digit_pid() -> None:
    s = supp.SuppressionSet(parcel_ids=frozenset({supp._norm_pid("3120630")}))
    # Operator typed '3120630'; the stored/served PID is the 8-char '03120630'. Both must match.
    assert s.has_parcel("03120630")
    assert s.has_parcel("3120630")
