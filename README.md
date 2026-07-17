# Charlotte-Mecklenburg Housing Trends & Owner-Pattern Analyzer

Ingests Mecklenburg County (Charlotte, NC) parcel + deed data, resolves owner identity, and
surfaces three things through a tabbed web dashboard:

1. **Purchasing trends** — price/sqft over time, sales volume & velocity, buyer/seller accumulation flow.
2. **Multi-property owners** — individuals holding 2 / 3-5 / 6+ residential parcels.
3. **Frequent movers** — v1 ships **recent single-sale movers** (from the CAMA last-sale-date);
   full median-hold-time detection is deferred to v2 with the deeds source (see below).

Public-record data, analyzed with a **mask-by-default, aggregate-first** posture. See PII notes below.

---

## Status (v1 data layer + analytics + API: implemented)

The batch pipeline (ingest → resolve → analytics), the derived-table data model, and the
FastAPI read layer are implemented and unit-tested. The CAMA attribute source has been
**resolved** (below). Deeds ingestion and full hold-time frequent-mover detection are
**deferred to v2** and left as clearly-marked stubs. Build order is in `ARCHITECTURE.md`.

**v1 scope highlights / caveats:**
- **CAMA resolved** to the Mecklenburg "Tax Parcel Ownership" feature service (427,682 parcels).
- **No square footage / year built** in that source — `price/sqft` trends are degraded (the
  divide-by-zero guard is implemented and tested, but yields empty until a sqft source is added).
  Sales **volume** and **velocity** work off v1 data today; `amt_totalvalue` (assessed value) is
  used for the multi-home value output.
- **Frequent movers = "recent single-sale movers"** (last-sale within a configurable window),
  explicitly labeled as a v1 proxy — NOT hold-time, NOT move-frequency. Replaced by the deeds
  chain in v2.

---

## Two data sources

The two headline features split cleanly across two sources.

### 1. POLARIS — parcel geometry (live, free, CONFIRMED)

ArcGIS REST, paginated:

```
https://gis.charlottenc.gov/arcgis/rest/services/CountyData/Parcels/MapServer/0/query
```

- `maxRecordCount = 3000`, `supportsPagination = true` → paginate with `resultOffset` / `resultRecordCount`.
- Output in `EPSG:4326` for the web map.
- **Geometry-only.** Real fields: `OBJECTID, MAP_BOOK, MAP_PAGE, MAP_BLOCK, LOT_NUM, NC_PIN, PID, PARCEL_TYPE, CONDO_TOWN_FLAG, Legal_From, Shape`. Mapped in `config/field_map.yaml`.

Owner name, mailing/situs address, land-use, sale date/price, sqft, and year built are **not**
on this layer.

### 2. CAMA attributes — RESOLVED (bulk primary + optional REST delta)

Parcel attributes come from the Mecklenburg County **"Tax Parcel Ownership"** feature service,
found on the county ArcGIS Hub (2026-07-15):

```
https://meckgis.mecklenburgcountync.gov/server/rest/services/TaxParcel_Camaownershipvalues/FeatureServer/0
```

- **Not Cloudflare-gated** (unlike `maps.mecklenburgcountync.gov`, which 403/404/520s naive
  clients). `maxRecordCount = 2000` → paginate with `resultOffset` / `resultRecordCount`.
- **427,682 parcels** on 2026-07-15 (matches the ~424k expected initial load); 276,582 are
  `SINGLE FAMILY RESIDENTIAL`. **PID join to POLARIS confirmed exact** (same 8-char zero-padded id).
- Field map + the residential land-use allowlist (resolved from the live 162-value use domain)
  are in `config/attribute_field_map.yaml`.
- **Bulk = primary** (`meck-housing pull-cama` — full pull). An **optional best-effort REST delta**
  (`pull-cama --since YYYY-MM-DD`) filters on the sale-date field for nightly incrementals; it is
  guarded and not a replacement for the bulk pull.
- **Gaps:** this ownership view has **no `heated_sqft` and no `year_built`** column. Documented
  in the field map; those logical fields are always `None` in v1. Building-detail sqft is a v2 item.

### 3. Register of Deeds — DEFERRED to v2 (stubs only)

The full grantor→grantee chain (online index March 1990→present) is the only source that
supports **real** hold-time / move-frequency detection. **Deeds are not ingested in v1**
(Kirk-confirmed). `ingest/deeds_ingest.py`, `resolve/reconcile.py`, and the deed-based
`analytics.frequent_movers.compute_frequent_movers` are clearly-marked v2 stubs that raise if
called. v1 substitutes "recent single-sale movers" from the CAMA last-sale-date.

When v2 lands: bulk data is a **paid request under N.C.G.S. §161-10** through the Register of
Deeds office (the sanctioned path). **No scraping** of `meckrod.manatron.com`. `deeds_ingest.py`
reads a **local file drop** in `deeds_raw/` (gitignored, PII); real columns/format go in
`config/deeds_field_map.yaml` once a sample export exists. Filter doc types to conveyances only.

---

## Owner identity resolution (§3)

There is no person ID, so both headline features depend on entity resolution (batch, never per-request):

1. **Normalize** the owner name (uppercase, strip punctuation, normalize suffixes, split
   multi-owner strings, sort tokens so `SMITH JOHN` == `JOHN SMITH`).
2. **Fingerprint** = normalized name + normalized mailing address. Same fingerprint across
   parcels = same owner (high precision). This is the v1 identity.
3. **Fuzzy match** near-duplicates sharing a mailing address — an **extension, off by default**
   (`config.identity.fuzzy_match.enabled`). Trades precision for recall; needs review.

**Entity filter:** every owner is tagged `INDIVIDUAL` or `ENTITY` (LLC/trust/corp/…). Default
views show individuals only, but entities stay queryable so the filter is auditable and reversible.

**Known precision/recall tradeoffs:**
- Two different `JOHN SMITH` at different addresses stay separate (good).
- Same name + same address that are actually different people: rare, accepted.
- A mailing-address change over time can split one true owner into two fingerprints.

---

## Thresholds are config, not magic numbers

All analytic constants live in `config/config.yaml` with comments tying each back to the spec
(handoff §4). Nothing is hardcoded in the modules.

- **Multi-home tiers:** `2`, `3-5`, `6+` residential parcels.
- **Frequent mover (v2, deeds):** median hold time `< 5` years (`median_hold_years`) **and**
  `>= 3` transactions (`min_transactions`). Kept in config for when deeds land.
- **Recent mover (v1):** `recent_sale_years` (default 3) — a parcel's last sale within the window.
- **Entity keywords**, identity suffixes, trend grouping/period, small-cell suppression — all in config.

---

## PII posture (§6)

- Owner names are ingested **in full** (public record).
- The **API masks names by default** (e.g. `J. S█████`) with an explicit per-row reveal toggle.
  Masking is enforced **server-side** (`api/masking.py`) so a UI bug can't leak unmasked data.
- Every view **leads with aggregates** (counts, medians), not named individuals.
- **No unauthenticated bulk owner list** route (`config.pii.disallow_unauthenticated_bulk`).
- UI footer disclaimer mirrors the county's no-warranty language: public record, as-is, may
  contain errors, not for legal use.

Surfacing individuals' ownership/movement patterns has ethical weight — that is why the posture
is mask-by-default and aggregate-first, not a bolt-on.

---

## Public-launch safeguards (legal review)

Deployment is PUBLIC, so the following hard safeguards are in place on top of the PII posture:

### Takedown / opt-out + address-confidentiality suppression (C2)

Anyone can request that a person or a parcel be **removed** from all outputs. Suppression is real
removal, not a soft hide: matching entities are deleted from the derived tables at batch time AND
filtered at the serving boundary (every API response, the map GeoJSON, tables, and trend
aggregates). There is no reveal path around a suppression.

**Why this matters — NC Address Confidentiality Program (NCGS Ch. 15C).** North Carolina's
Address Confidentiality Program lets survivors of domestic violence, sexual assault, stalking, and
human trafficking keep their address out of public view. Re-aggregating public records can
re-expose exactly those people. We honor Ch. 15C participation and any opt-out/takedown request by
hard removal.

**How to file / process a takedown (operational hook):**

1. A requester references either the **parcel PID** (public, shown on the map) or the **opaque
   owner id** (`ownerId`, shown on API rows — not a name, so no new PII is collected).
2. An operator runs the CLI, which appends the entry to `config/suppression.yaml` and immediately
   re-runs the pipeline so the derived tables no longer contain the entity:

   ```bash
   # by parcel (e.g. a Ch.15C participant's home):
   uv run meck-housing suppress --parcel-id 03120630 --reason "Ch.15C ACP participant"
   # by owner (opt-out): --fingerprint is the OPAQUE ownerId HASH from an API row (32 hex chars),
   # NOT a raw name|address string. A raw value is rejected loudly (it would be PII-in-plaintext
   # AND would never match the hash-keyed suppression, silently leaving the person live):
   uv run meck-housing suppress --fingerprint 3f2a9c8b1d4e5f60718293a4b5c6d7e8 --reason "opt-out"
   # after hand-editing suppression.yaml, just re-apply:
   uv run meck-housing suppress-apply
   ```

3. `config/suppression.yaml` is the durable record. The `reason` field documents *why* and is
   **never served**. See the file header for the full format.

The disclaimer (served on every response and shown in the UI footer) carries the takedown contact
placeholder.

> **LAUNCH BLOCKER — set a real takedown address.** The disclaimer ships with the obviously-fake
> placeholder `takedown@example.org`. **Replace it with a real, MONITORED address before public
> launch.** A takedown path that routes to an unmonitored mailbox is a Ch. 15C safety failure. The
> placeholder is deliberately fake so it cannot ship unnoticed; do not invent a plausible-looking
> address that hides the gap. (`_TAKEDOWN_CONTACT_PLACEHOLDER` in `api/app.py`.)

### Rate-limiter single-process constraint (B3)

The rate limiter (H1) is an **in-memory, per-process** token bucket. **The public deployment MUST
run as a single process.** Multiple workers/replicas each keep their own buckets, so the effective
limit becomes `limit × worker_count` and every restart resets the buckets — silently weakening the
anti-enumeration guard. `meck-housing serve` pins `workers=1`; `config.rate_limit.single_process_only`
(default `true`) makes the app log a loud `ratelimit.multiprocess_misconfigured` warning at startup
if it detects `MECK_WEB_CONCURRENCY > 1`. To scale horizontally, swap the store for Redis behind the
existing `RateLimiter` interface first (the routes do not change).

### Real client IP behind a proxy/CDN (B2)

A public deploy behind a proxy/CDN sees the **proxy's** IP on `request.client.host`, which would
collapse the rate limiter to one global bucket and make the reveal audit ("who unmasked names")
useless. `config.rate_limit.trusted_proxy` fixes this: when `enabled`, the `X-Forwarded-For` /
`X-Real-IP` header is trusted **only when the direct peer is in `trusted_cidrs`** (the proxy's
egress ranges); otherwise the header is ignored, so a spoofed header from an untrusted source can
never mint a fresh identity per request. Leave it `enabled: false` unless a known proxy sits in
front, and set the CIDRs to the proxy/CDN egress.

### No reverse-search-by-person (C3)

There is **no endpoint that accepts a name / person / fingerprint as a search input and returns
that person's holdings.** The multi-home route (`/api/owners/multi`) emits only the minimum the
feature needs per owner — tier, parcel **count**, masked name, and two aggregate stats — never a
parcel-by-parcel enumeration or a linkable per-person dossier. Map parcels come from
`/api/parcels/geo` as geometry with flags (no `ownerId`), so the map cannot be walked backward
into a person→parcels lookup. See `ARCHITECTURE.md` for the guardrail and its tradeoff.

### Rate limiting (H1), reveal audit (H2), small-cell trends (M3)

- **Rate limiting:** a config-driven token bucket (`config.rate_limit`) caps requests per client,
  strictest on the single-row reveal (the only PII path) and on the enumerable list routes. It's a
  privacy guard against enumeration, not an engagement lever.
- **Reveal audit:** every single-row reveal (including denied attempts) emits a structured
  `reveal.audit` log event (who / when / which `ownerId`). The raw name is never logged.
- **Small-cell trends:** `/api/trends` never serves a bucket below
  `config.trends.min_sales_per_bucket`, enforced at both write time and read time.

### Honest User-Agent (H4)

The ingest clients identify themselves honestly (`mecklenburg-housing-analyzer/…` + a contact URL)
— they do **not** masquerade as a browser. The confirmed POLARIS + CAMA bulk hosts are not
Cloudflare-gated, so an honest UA is accepted. If a Cloudflare-gated county host ever blocks the
honest UA, that is a signal to use the sanctioned bulk-download path, **not** to disguise the
client. Replace the placeholder contact URL before launch.

---

## Stack

- **Backend / pipeline:** Python 3.13, FastAPI, pandas + GeoPandas, httpx, SQLAlchemy + PostGIS
  (`psycopg`), Pydantic, structlog, Typer. `uv` + `pyproject.toml`, Ruff, mypy strict, pytest.
- **Storage:** Postgres + PostGIS. Staging tables (raw pulls) + derived tables (resolved owners,
  precomputed analytics). The API reads derived tables only.
- **Frontend:** Next.js 16 / React 19 / TypeScript strict, Tailwind v4, three tabs (Map / Tables /
  Charts). MapLibre GL for the map, Recharts for the charts. See `frontend/README.md`.

---

## Running

### Database setup (Postgres + PostGIS)

The batch pipeline and API need Postgres with the PostGIS extension. The pure functions
(normalize, classify, masking, analytics math) run and are tested **without** a database; only
the load/serve steps need one.

```bash
# Local Postgres with PostGIS (example: Docker)
docker run -d --name meck-pg -e POSTGRES_PASSWORD=pw -p 5432:5432 postgis/postgis:16-3.4
# Create the database, then set MECK_DATABASE_URL in .env, e.g.:
#   MECK_DATABASE_URL=postgresql+psycopg://postgres:pw@localhost:5432/meck
```

`meck-housing init-db` runs `CREATE EXTENSION IF NOT EXISTS postgis` (needs superuser on first
run) and creates all tables.

### Pipeline end-to-end

```bash
uv sync
cp .env.example .env                 # set MECK_DATABASE_URL

uv run meck-housing init-db          # PostGIS + tables
uv run meck-housing pull-polaris     # ~424k parcel geometries -> staging_parcel (throttled)
uv run meck-housing pull-cama        # bulk CAMA attributes -> staging_cama
# uv run meck-housing pull-cama --since 2026-06-01   # optional best-effort REST delta
uv run meck-housing resolve          # owners + owner_parcel (derived)
uv run meck-housing analytics        # multi_home / recent_mover / trend_bucket (derived)
uv run meck-housing serve            # FastAPI over derived tables (masked, read-only)

# uv run meck-housing ingest-deeds   # v2 — deeds deferred; raises in v1

# Takedown / opt-out (C2): remove a parcel or owner from all outputs, then re-run the pipeline.
uv run meck-housing suppress --parcel-id 03120630 --reason "Ch.15C ACP participant"
uv run meck-housing suppress-apply   # re-apply the current suppression.yaml after a hand-edit
```

### Tests

```bash
uv run pytest                    # unit tests (no DB, no network)
uv run pytest -m live            # opt-in: hits the live POLARIS service
uv run pytest -m integration     # opt-in: needs a local Postgres/PostGIS (MECK_DATABASE_URL)
```

### Frontend

```bash
cd frontend && npm install && npm run dev
```

---

## Legal / usage note (§9)

Public records, but check Mecklenburg County GIS terms of use for automated bulk access and
rate limits before scheduling aggressive POLARIS pulls. Throttle nightly jobs and cache
aggressively (`POLARIS_REQUEST_DELAY_SECONDS`). Register of Deeds bulk data is a paid, formal
request under N.C.G.S. §161-10 — the sanctioned path; **do not scrape the portal** to avoid the
fee or its ToS.
