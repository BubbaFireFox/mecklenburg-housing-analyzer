---
title: "DECISIONS - Mecklenburg Housing Analyzer scaffold"
created: 2026-07-15
tags: [project, decisions, housing, gis]
status: stable
owner: kirk
authored_by: software-architect
phase: 0-scaffold
consumes: HANDOFFs.md, ARCHITECTURE.md
---

# DECISIONS

Locked scaffold decisions. These are the inputs the implementing engineers must respect. Each
traces to the handoff or to a house convention. Where the handoff left a value "recommended",
the recommendation is adopted and recorded here.

---

## D1. Storage is Postgres + PostGIS (not DuckDB)

**Decision:** Postgres + PostGIS for staging and derived tables. SQLAlchemy 2 + GeoAlchemy2 +
psycopg3. `create_all` for v1 schema; Alembic deferred.

**Rationale:** Handoff §5 specifies it, and geometry + a concurrently-read web API want PostGIS.
The arb-bot's DuckDB choice was for a single-process replay tool; wrong fit here.

**Source:** handoff §5.

---

## D2. Entity resolution + analytics are BATCH; the API is read-only over derived tables

**Decision:** No API route runs normalization, reconciliation, or analytics. All computed numbers
come from derived tables written by the batch pipeline (CLI / nightly scheduler).

**Rationale:** Handoff §5. Resolution is global and expensive; per-request compute would be slow
and would push toward storing per-user state. A thin read layer keeps data flows minimal and cacheable.

**Source:** handoff §5. **Implication:** `api/app.py` handlers only query; they never import `resolve.*`/`analytics.*`.

---

## D3. CAMA attribute source is a pluggable client, joined on PID — SCOUT PENDING

**Decision:** The POLARIS parcel layer is treated as geometry-only (confirmed). Owner/address/
land-use/sale/sqft come from a separate CAMA source behind `ingest/cama_client.py` +
`config/attribute_field_map.yaml`, joined to geometry on `PID`. Its field names are TODO; **not invented**.

**Rationale:** Live validation confirmed the parcel endpoint carries no attributes. A parallel scout
is locating the CAMA source. Isolating it keeps the unknown shape from leaking into the pipeline.

**Source:** handoff §2a + live-validated facts. **Blocker:** owner/trend/multi-home substance waits on the scout.

---

## D4. Deeds ingest reads a local file drop, not a live call — no scraping

**Decision:** `ingest/deeds_ingest.py` reads `deeds_raw/` (gitignored, PII). Bulk data is acquired
via the paid N.C.G.S. §161-10 request through the Register of Deeds office. The portal
(`meckrod.manatron.com`) is **not** scraped to evade fees or ToS.

**Rationale:** Handoff §2b, §9. No sanctioned live API exists; the file drop decouples the build from
acquisition and removes the incentive to scrape. Mission: model the transparency we advocate.

**Source:** handoff §2b, §9.

---

## D5. Thresholds live in config/config.yaml with comments — no magic numbers

**Decision:** Multi-home tiers (2 / 3-5 / 6+), frequent-mover median hold (default 5y) + min
transactions (>=3), entity keywords, identity suffixes, trend grouping, small-cell suppression —
all in `config/config.yaml`, each commented to its spec clause. Validated by a Pydantic model.

**Rationale:** Handoff §4 is explicit. Kirk prefers documented constraints up front over scattered constants.

**Source:** handoff §4.

---

## D6. Owner identity = normalize + fingerprint (v1); fuzzy is a config-gated extension

**Decision:** v1 identity = normalized name + normalized mailing address fingerprint (handoff §3
steps 1 & 2). Fuzzy near-duplicate matching (step 3) ships behind `config.identity.fuzzy_match.enabled`,
**off by default**. Every owner is tagged INDIVIDUAL/ENTITY; default views show individuals but
entities stay queryable.

**Rationale:** High precision, no review burden for v1. Fuzzy trades precision for recall and needs review.

**Source:** handoff §3.

---

## D7. PII masking is enforced server-side, mask-by-default, no bulk unmask

**Decision:** `api/masking.py` masks owner names by default; the only path a raw name passes is an
explicit **per-row** reveal. No unauthenticated route returns the full owner list. Views lead with
aggregates. UI footer carries the county-style no-warranty disclaimer.

**Rationale:** Handoff §6 + mission. Enforcing at the API (not the UI) means a frontend bug cannot leak PII.

**Source:** handoff §6, §9.

---

## D8. Python 3.13 target (house convention)

**Decision:** `requires-python >= 3.13`, Ruff `target-version = py313`, mypy `python_version = 3.13`.

**Rationale:** Stated house Python convention for this scaffold. (The arb-bot pins 3.12; this project
follows the newer stated target — note the divergence for anyone cross-referencing.)

**Source:** scaffold instructions.
