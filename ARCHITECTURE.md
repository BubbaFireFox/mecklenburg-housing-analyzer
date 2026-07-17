---
title: "ARCHITECTURE - Mecklenburg Housing Trends & Owner-Pattern Analyzer"
created: 2026-07-15
tags: [project, architecture, housing, gis, deinfluence]
status: draft
owner: kirk
authored_by: software-architect
phase: 0-scaffold
consumes: HANDOFFs.md
---

# ARCHITECTURE

## Overview

A batch-ingest + web-dashboard system that pulls Mecklenburg County parcel geometry (POLARIS),
a pluggable CAMA attribute source, and Register of Deeds transfer history; resolves owner
identity; and serves **precomputed** aggregates through a FastAPI backend to a three-tab Next.js
dashboard (Map / Tables / Charts). Storage is Postgres + PostGIS. Entity resolution and analytics
are **batch jobs**, never per-request — the API only reads derived tables.

## Summary of decisions

| Area | Choice | Why |
|---|---|---|
| Language (pipeline/API) | **Python 3.13** | pandas/GeoPandas for tabular + geometry work; FastAPI; matches house Python convention (arb-bot). |
| API | **FastAPI + uvicorn** | Serves precomputed aggregates; async-ready; typed. |
| Storage | **Postgres + PostGIS** | Handoff §5; geometry-native, one DB for staging + derived. |
| ORM / driver | **SQLAlchemy 2 + GeoAlchemy2 + psycopg3** | Typed core/ORM, PostGIS geometry columns. |
| HTTP client | **httpx** | Sane timeouts, sync + async, easy to test. |
| Geometry | **GeoPandas / shapely** | ArcGIS rings → WKT → PostGIS; GeoJSON out for the map. |
| Config | **YAML + Pydantic** | Thresholds are documented constraints (handoff §4), diff-friendly. |
| CLI | **Typer** | Batch entrypoints (`pull-polaris`, `resolve`, `analytics`, `nightly`). |
| Logging | **structlog** | Structured ingest/audit trail. |
| Frontend | **Next.js 16 / React 19 / TS strict / Tailwind v4** | House frontend convention (portfolio). |
| Map / charts | **MapLibre GL + Recharts** | Handoff §5; open, no proprietary map SDK. |
| Packaging | **uv + pyproject.toml**, src layout | House convention. |

### Why this shape

- **Batch vs request.** Owner resolution is expensive and global; running it per request would
  be slow and would tempt storing per-user state. Making batch the *only* path to computed
  numbers keeps the API a thin, cacheable read layer (handoff §5) — and keeps user data flows minimal.
- **Pluggable CAMA seam.** The confirmed POLARIS layer is geometry-only; attributes come from a
  source still being scouted. Isolating it behind `ingest/cama_client.py` + `attribute_field_map.yaml`
  means the unknown source can't leak its shape into the rest of the pipeline.
- **Deeds as a file drop.** No sanctioned live API exists; the paid §161-10 export has lead time.
  Reading `deeds_raw/` decouples the build from acquisition and removes any incentive to scrape.

## Components

### Ingest (`ingest/`)
- **arcgis_client** — paginated POLARIS geometry pull → `ParcelGeometry`. Real fields confirmed
  (`field_map.yaml`). In → service URL + field map; out → parcel geometry rows. Separate because
  it's the one confirmed-live source and can be built now.
- **cama_client** — pluggable CAMA attribute reader → `CamaRow`. **SCOUT PENDING.** In → attribute
  field map; out → owner/address/sale/sqft rows keyed by PID. Separate so the unknown source is swappable.
- **deeds_ingest** — reads `deeds_raw/` bulk export → `DeedRecord`. In → drop dir + deeds field map;
  out → raw conveyance rows. Separate because it's file-drop, PII-bearing, and paid-access.

### Resolve (`resolve/`)
- **normalize** — owner string → normalized name + mailing fingerprint (identity steps 1 & 2;
  fuzzy step 3 gated off). Separate: pure functions, heavily tested, reused by parcels and deeds.
- **classify** — owner string → `INDIVIDUAL` / `ENTITY`. Separate: auditable keyword rule set.
- **reconcile** — join parcels ↔ deeds on PID + book/page (fuzzy for old records) → per-fingerprint
  `TransactionInterval` chains. Separate: the fuzzy-join complexity is isolated here with a confidence score.

### Analytics (`analytics/`) — all write DERIVED tables
- **trends** — price/sqft, volume, velocity, accumulation flow by area × period (handoff §4a).
- **multi_home** — tiered flag over INDIVIDUAL + RESIDENTIAL fingerprints (§4b).
- **frequent_movers** — median-hold-time flag over reconciled deed chains (§4c).

### Storage (`db/`)
- **models** — SQLAlchemy staging + derived tables. **load_postgres** — replace-load staging,
  rewrite derived. **engine / schema** — connection + PostGIS bootstrap.

### API (`api/`)
- **app** — FastAPI routes over derived tables only. **masking** — server-side mask-by-default (§6).

### Frontend (`frontend/`)
- Three tabs: **Map** (MapLibre parcel/heatmap layers), **Tables** (sortable, masked), **Charts**
  (Recharts trends). Talks only to the FastAPI aggregate endpoints.

## Data flow

```
POLARIS geometry ─┐
CAMA attributes  ─┼─► staging_parcel / staging_cama ─► normalize+classify ─► owner (derived)
deeds_raw/ export ┘                                         │                     │
                                staging_deed ──────────────►reconcile──►intervals─┤
                                                                                   ▼
                                            analytics (trends / multi_home / movers) ─► derived tables
                                                                                   ▼
                                                    FastAPI (masked, aggregate) ─► Next.js tabs
```

## Key interfaces

- **Field maps** (`config/*.yaml`): real source field → logical field. The single point where an
  external schema meets the pipeline. Confirmed for POLARIS; TODO for CAMA + deeds.
- **Domain types** (`types.py`): `ParcelGeometry`, `CamaRow`, `DeedRecord`, `OwnerFingerprint`,
  `TransactionInterval` — the stable contract between stages.
- **API**: the full endpoint list, request params, and response shapes are the canonical
  contract in **[API contract](#api-contract)** below — that section is the single source of
  truth both the FastAPI backend and the Next.js frontend must match. All list/aggregate routes
  return masked, precomputed aggregates; the sole route that returns a raw name is the single-row
  reveal (`POST /api/owners/{ownerId}/reveal`), one owner per request.

## API contract

Canonical HTTP contract — the single source of truth reconciling backend (`api/app.py`) and
frontend (`frontend/src/lib/{types,api,mocks}.ts`). **JSON field names are `camelCase`** on every
owner/parcel/trend payload. Owner names are **masked by default everywhere**; the only unmasked
name comes from the single-row reveal route.

### Cross-cutting rules

- **`ownerId`** is a stable, opaque **one-way hash** of the owner fingerprint (SHA-256 of
  `normalized_name|street|city|state|zip`, truncated to 128 bits / 32 hex chars — see
  `resolve/owner_id.py`), **never the name and never the raw fingerprint**. The raw fingerprint
  contains the unmasked name AND mailing address, so it never leaves the server; only this hash is
  serialized. `ownerId` appears on every owner-bearing row and is what the client passes back to
  request a reveal. It is safe to expose (the name/address cannot be recovered from it). The
  server keeps a `owner.owner_id` → owner lookup so the single-row reveal resolves the hash back to
  exactly one name. Suppression entries reference this same hash (what an operator copies from an
  API row), and batch-time deletion resolves the hash → fingerprint via the owner table.
- **Single-row reveal only.** `POST /api/owners/{ownerId}/reveal` returns exactly one name. There
  is **no query param and no route that unmasks more than one owner per request** — no bulk-unmask
  surface exists. The list routes (`/api/owners/multi`, `/api/owners/movers`) never reveal.
- **Masking is server-side** (`api/masking.py`), so a frontend bug cannot leak PII.
- **No reverse-search-by-person (C3).** No route accepts a name / person / fingerprint as a
  *search* input. `ownerId` is only ever an echo-back for the single-row reveal — passing it (or a
  name) as a query param to a list route is ignored, never a lookup. See "Guardrail C3" below.
- **Suppression (C2)** is applied at the serving boundary (`api/suppression.py`) on top of
  batch-time deletion: opt-out / takedown owners (by fingerprint) and parcels (by PID) are absent
  from every response, the map, tables, and trends — and are never revealable.
- **Rate-limited (H1):** a config-driven token bucket caps requests per client, strictest on the
  reveal route and the enumerable list routes (anti-enumeration, not an engagement lever).
- **INDIVIDUAL by default.** Owner routes return individuals only unless `include_entities=true`.
- Every response carries a `disclaimer` string (county no-warranty language). Clients may ignore it.
- Pagination is offset-based with a hard `limit` cap of **200** on owner routes (privacy guard).

### `GET /api/health`
`200 → { "status": "ok" }`

### `GET /api/trends`
Query: `area?` (ZIP), `metric?` (`price_per_sqft|sales_volume|velocity`).
```jsonc
{
  "disclaimer": "…",
  "buckets": [
    { "area": "28202", "areaKind": "zip", "period": "2026-03",
      "metric": "sales_volume", "value": 10, "sampleSize": 10 }
  ],
  "accumulation": [],   // net parcels gained/lost per masked owner over the window.
                        // v1 EMPTY: needs the Register-of-Deeds buy/sell chain (deeds deferred).
                        // v2 rows: { ownerMasked, ownerId, entityType, netParcels, windowLabel }
  "areas": ["28202"]    // distinct areas present, for the area selector
}
```
`areaKind` is `"zip"` in v1 (`config.trends.group_by`); `"neighborhood"` is a §8 open item.

### `GET /api/owners/multi`
Query: `tier?` (`2|3-5|6+`), `include_entities?` (default `false`), `limit?` (≤200), `offset?`.
**No name/person/fingerprint search param (C3):** this is a filtered *list*, not a lookup-by-person.
Each owner row is the multi-home feature minimum (tier, parcel count, masked name, aggregate stats)
— **no parcel enumeration, no per-person dossier.** Suppressed owners are absent (C2).
```jsonc
{
  "disclaimer": "…",
  "summary": { "by_tier": { "3-5": 1, "6+": 2 } },   // aggregate-first
  "owners": [
    { "ownerId": "fpA", "ownerMasked": "S████ J███", "entityType": "INDIVIDUAL",
      "tier": "3-5", "parcelCount": 3, "totalAssessedValue": 900000.0,
      "geographicSpread": 2 }
  ]
}
```

### `GET /api/owners/movers`  (v1 recent-sale proxy)
Query: `recent_only?` (default `true`), `limit?` (≤200), `offset?`. One row **per owner**.
```jsonc
{
  "disclaimer": "…",
  "method_note": "v1 proxy: … NOT hold-time or move-frequency … (deferred to v2).",
  "summary": { "recent": 1, "total": 2 },
  "movers": [
    { "ownerId": "fpA", "ownerMasked": "S████ J███", "entityType": "INDIVIDUAL",
      "flagged": true, "yearsSinceLastSale": 1.1, "recentSaleCount": 1 }
  ]
}
```
Fields are the truthful v1 recent-sale proxy: `yearsSinceLastSale` = owner's most-recent sale;
`recentSaleCount` = owner's parcels sold inside the recent window; `flagged` = any recent.
**No `medianHoldYears`** — that is a v2 deed-chain field and is intentionally absent from v1.

### `POST /api/owners/{ownerId}/reveal`  (the ONLY unmask path)
Unmasks exactly one owner. Gated by `config.pii.allow_reveal_toggle` (`403` if disabled);
`404` for an unknown `ownerId` (so we don't confirm which fingerprints exist). A **suppressed**
(opt-out / takedown) owner also returns `404` — never revealable (C2). Every call, including
denied ones, emits a structured `reveal.audit` log event with `owner_id` + client + outcome (H2);
the raw name is never logged. Rate-limited by the strict `reveal` tier (H1).
```jsonc
{ "ownerId": "fpA", "ownerFull": "SMITH JOHN" }
```

### `GET /api/parcels/geo`
Query: `bbox?` (`minLon,minLat,maxLon,maxLat`, `400` if malformed), `limit?` (≤10000).
GeoJSON `FeatureCollection` (EPSG:4326). Per-feature props carry only flags — **no owner name**:
```jsonc
{
  "type": "FeatureCollection", "disclaimer": "…",
  "features": [
    { "type": "Feature", "geometry": { "type": "Polygon", "coordinates": [...] },
      "properties": {
        "parcelId": "07310101",
        "entityType": "INDIVIDUAL",
        "multiHomeTier": null,        // null | "2" | "3-5" | "6+"
        "moverFlagged": false,
        "pricePerSqft": 142           // null if unknown
      } }
  ]
}
```

## Data model

Staging (replaced each ingest): `staging_parcel` (PID + **nullable** geometry — a parcel whose
boundary fails to parse loads with NULL geom rather than aborting the pull), `staging_cama`
(attributes; **surrogate `id` PK, non-unique `parcel_id`** so condos/multi-unit parcels that share
one PID across distinct owners are all preserved — plus a `situs_zip` column populated from the
MasterAddress join, since the CAMA situs string carries no ZIP), `staging_deed` (conveyances).
Derived (rewritten by analytics): `owner` (fingerprint + **`owner_id` opaque hash** + entity_type),
`multi_home_flag`, `frequent_mover_flag`, `trend_bucket`. Migrations: `create_all` for v1; adopt
Alembic only when the schema starts churning.

## Trade-offs

- **Postgres+PostGIS over DuckDB** (unlike arb-bot): geometry + a web-serving API want PostGIS and
  concurrent reads. Heavier to stand up; correct for this shape.
- **Fingerprint identity over fuzzy** for v1: high precision, low recall, no review burden. Fuzzy is
  config-gated for later.
- **File-drop deeds over live**: adds a manual acquisition step but is the only sanctioned, no-scrape path.

## Mission alignment check

- **Makes the right thing easy:** masking is server-side and default-on; the *awkward* path is
  exposing raw PII (single-row, explicit reveal only) — there is no bulk-unmask route to reach for.
- **Data minimization:** the API stores/serves derived aggregates; no user accounts, no analytics/
  trackers, no per-user state. Anonymous use works for everything.
- **Open + inspectable:** open formats (GeoJSON, YAML, Postgres), open map stack (MapLibre), thresholds
  visible in config, flags shipped with their supporting intervals so the analysis is auditable.
- **No-scrape / respect-source:** the deeds design removes the incentive to scrape; POLARIS pulls are
  throttled. This tool is *about* transparency of manufactured market pressure — it must model transparency itself.

## Public-launch guardrails (legal review) — for the critic

Deployment is PUBLIC. These are first-class, tested layers, not bolt-ons.

### Guardrail C3 — no reverse-search-by-person (precise statement + tradeoff)

**The rule.** No endpoint takes a person/name/fingerprint as a *search key* and returns that
person's holdings. Concretely:

- **(a) No name-search input exists anywhere.** No route has a `name` / `owner` / `q` /
  `fingerprint` search parameter. Unknown query params are ignored by FastAPI, so appending one to
  a list route does not filter or look anything up (asserted in `tests/test_api.py`).
- **(b) `/api/owners/multi` is trimmed to the multi-home FEATURE minimum:** per owner it returns
  `tier`, parcel **COUNT**, masked name, and two aggregate stats (`totalAssessedValue`,
  `geographicSpread`). It does **not** serve a parcel-by-parcel enumeration, and it is not a
  per-person dossier you can pull by opaque id — there is no "give me ownerId X's parcels" route.
- **(c) Flagged parcels for the map are served as PARCELS, not as a person→parcels lookup.**
  `/api/parcels/geo` returns geometry + flags (`multiHomeTier`, `moverFlagged`) and carries **no
  `ownerId` and no name** on any feature. The map can shade a multi-owner's parcels via the tier
  flag, but you cannot invert the map into "all parcels owned by this person."

**Why `ownerId` on list rows is still safe.** `ownerId` is a one-way hash of the fingerprint (not
the fingerprint itself, and not the name — the raw name|address string never leaves the server).
It exists only so the client can echo it back to the *single-row* reveal (one name per request,
rate-limited, audited, suppression-aware). It is not a queryable index: no route accepts it to
return parcels or to widen a reveal. The reveal → name mapping is a server-side `owner.owner_id`
lookup — exactly the one-owner-at-a-time disclosure the PII posture already sanctions.

**Tradeoff (explicit, for the critic).** Because we do not serve a person→parcels endpoint, a
legitimate "show me this owner's N parcels on the map" drill-down is *not* directly supported —
the UI can only highlight parcels that already carry a multi-home/mover flag, not enumerate one
specific person's holdings. We accept that lost affordance: a per-person parcel-enumeration
endpoint is precisely the reverse-search surface C3 forbids, and adding it (even keyed by opaque
id) would turn the tool into a "look up everything this individual owns" dossier — the exact
stalking/harassment vector the mission and Ch. 15C guard against. The multi-home *pattern* (counts,
tiers, spread) is surfaced as an aggregate; the individual parcel list stays out of the API.

### Suppression (C2) — two enforcement points

`config/suppression.yaml` lists owner **ownerId hashes** and/or parcel PIDs to remove. A
`fingerprint` value MUST be the 32-hex opaque ownerId hash — a raw `NAME|ADDR|…` string is
**rejected loudly** at both the CLI and the loader (B1): it would be PII-in-plaintext AND would
never match the hash-keyed suppression, silently leaving the person live. Enforced (1) at **batch
time** — `batch.resolve_owners` deletes suppressed rows from the analytics inputs (`owner`,
`owner_parcel`, `staging_parcel`) *before* `compute_analytics`, so the entity is absent from every
derived table AND from trend aggregates; and (2) at the **serving boundary** — `api/suppression`
filters the owner lists **at the SQL level** (`AND o.owner_id NOT IN (:suppressed)`, so suppression
holds across pagination — B4), drops map features by PID **and** by a suppressed owner's parcels
(R1), and blocks reveal, as defence-in-depth for takedowns that land between pipeline runs. The
serving-side list **reloads on a short TTL** (`config.suppression.reload_seconds`, B4), so a
hand-edit takes effect without a restart (batch deletion still needs `suppress-apply`). The coarse
tier histogram and ZIP trend buckets are kept clean by batch deletion, not re-filtered at serving
time (R3) — they carry no per-owner identity. Removal is real (DELETE), irreversible-by-default
(re-adding requires editing the file and re-running, which re-deletes). Operated via
`meck-housing suppress`.

### Rate limiter: single-process constraint + proxy-aware identity (B2/B3)

The token bucket (`api/ratelimit.py`) is **in-memory and per-process**, which is honest only for a
**single-process** deploy. `meck-housing serve` pins `workers=1`; with
`config.rate_limit.single_process_only` (default true) the app logs a loud
`ratelimit.multiprocess_misconfigured` warning at startup if `MECK_WEB_CONCURRENCY > 1`. To scale
out, swap the store for Redis behind the same `RateLimiter` interface — the routes don't change.
Client identity for **both** the limiter and the reveal audit is derived by `client_identity`,
which trusts an `X-Forwarded-For`/`X-Real-IP` header **only** when the direct peer is in a
configured trusted-proxy CIDR (`config.rate_limit.trusted_proxy`); otherwise the header is ignored,
so a spoofed header cannot mint a fresh identity per request.

## Build order (handoff §7)

1. `arcgis_client` + `field_map.yaml` — pull one page, confirm fields (done: fields confirmed live).
2. Full paginated POLARIS pull → `staging_parcel`.
3. `normalize` + `classify` — fingerprints + entity tags. Trends/map/multi-home can ship off POLARIS+CAMA.
4. Deeds: kick off §161-10 acquisition in parallel; write `deeds_ingest` + `reconcile` against a sample.
5. Analytics batch → derived tables.
6. FastAPI endpoints over derived tables.
7. Next.js three-tab dashboard.
8. Scheduler (POLARIS nightly; deeds re-run on new export) + docs.

## Risks / open questions (handoff §8)

- CAMA source identity + fields (scout pending) — blocks owner/trend/multi-home substance.
- Whether a POLARIS/CAMA sales sub-table covers enough recent history to defer the deeds purchase.
- Deeds bulk format/cost/turnaround and whether portal ToS permits even sample automation.
- Real residential land-use codes (for the residential filter).
- POLARIS↔deeds join reliability for older, non-PID-stamped records.
- Neighborhood boundary source if trends want finer grain than ZIP.
