"""FastAPI app factory + routes (handoff §5). Reads derived tables only; masks by default.

Endpoints (canonical contract — see ARCHITECTURE.md "API contract"):
  GET  /api/trends                 -> {buckets, accumulation, areas} precomputed, no PII
  GET  /api/owners/multi           -> multi-home tiered flags (INDIVIDUAL by default), masked
  GET  /api/owners/movers          -> v1 recent single-sale movers (CAMA last-sale), masked
  GET  /api/parcels/geo            -> parcel GeoJSON for the map (geometry + flags, no raw PII)
  POST /api/owners/{ownerId}/reveal-> unmask exactly ONE owner (single-row reveal, no bulk)
  GET  /api/health                 -> liveness

`ownerId` is the owner fingerprint: a stable, opaque identifier that is NOT the name. It is
safe to expose (it's a hash of normalized name + mailing address) and is what the frontend
passes back to request a single-row reveal.

PII posture (handoff §6, D7): names are MASKED on every list/aggregate payload. The ONLY route
that returns an unmasked name is POST /api/owners/{ownerId}/reveal, and it returns exactly one
name per request. There is intentionally no query param or route that unmasks more than one
owner at a time — no bulk-unmask surface exists to reach for.

Public-launch hardening (legal review):
  - C2 suppression: opt-out / takedown entries (by owner fingerprint or parcel PID) are removed
    at BOTH the serving boundary (api/suppression.filter_*) and batch time (batch.py). A
    suppressed owner is not revealable. See api/suppression.py.
  - C3 no reverse-search-by-person: no route accepts a name/person/fingerprint as a SEARCH input;
    /api/owners/multi returns only minimal per-owner aggregates (no parcel enumeration, no
    person->parcels dossier). Map parcels come from /api/parcels/geo as geometry, without ownerId.
  - H1 rate limiting: config-driven token bucket (api/ratelimit.py), strictest on reveal.
  - H2 reveal audit: every reveal (incl. denied) emits a structured `reveal.audit` event.
  - M3 small-cell read guard: /api/trends never serves a bucket below min_sales_per_bucket.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import structlog
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker

from mecklenburg_housing.api import suppression as supp
from mecklenburg_housing.api.masking import mask_owner_name
from mecklenburg_housing.api.ratelimit import (
    RateLimiter,
    RateLimitMiddleware,
    client_identity,
    warn_if_multiprocess,
)
from mecklenburg_housing.config import AppConfig, env

log = structlog.get_logger(__name__)

# Public-launch disclaimer (legal review H5 / M1). This string is the backend source of truth;
# the frontend must surface it verbatim in a persistent footer (handed off separately). It layers
# five things on top of the county no-warranty language:
#   1. Derived re-aggregation — this is NOT the official county record.
#   2. Acceptable use — no harassment, stalking, or discriminatory targeting.
#   3. FCRA — not a consumer report; not for any FCRA-covered eligibility decision.
#   4. Individuals may appear in error (fingerprint precision/recall is imperfect).
#   5. Takedown / opt-out contact.
#
# TODO(LAUNCH-BLOCKER): `takedown@example.org` is a PLACEHOLDER. Kirk MUST set a real, MONITORED
# address (ideally via a config/env value, not this literal) BEFORE public launch — a takedown
# path that routes to an unmonitored mailbox is a Ch. 15C safety failure. Do NOT invent an address
# here; leaving it obviously-fake is deliberate so it can't ship unnoticed. See README "Takedown".
_TAKEDOWN_CONTACT_PLACEHOLDER = "takedown@example.org"  # TODO(LAUNCH-BLOCKER): replace before launch
DISCLAIMER = (
    "This is a DERIVED RE-AGGREGATION of public records from Mecklenburg County GIS and the "
    "Register of Deeds — it is NOT the official county record. Data is provided as-is, may "
    "contain errors, and is not for legal use (mirrors the county's own no-warranty language). "
    "Owner identity is inferred by an automated fingerprint that is imperfect: individuals may "
    "be grouped, split, or shown in error. "
    "ACCEPTABLE USE: this tool must not be used to harass, stalk, intimidate, or target any "
    "person, or for discriminatory targeting on the basis of any protected class. "
    "NOT A CONSUMER REPORT: this is not a consumer report and this service is not a consumer "
    "reporting agency under the Fair Credit Reporting Act (FCRA); it must not be used, in whole "
    "or in part, for any FCRA-covered eligibility decision (credit, insurance, employment, "
    "housing/tenancy, or similar). "
    "TAKEDOWN / OPT-OUT: to request suppression of a person or parcel (including NC Address "
    "Confidentiality Program participants, NCGS Ch. 15C), contact " + _TAKEDOWN_CONTACT_PLACEHOLDER
    + "."
)

# Hard ceiling on rows any owner endpoint returns per request. This is a privacy guard, not an
# engagement lever (mission): it exists so no single call can page the entire owner list, not
# to nudge behavior. Pagination is offset-based and explicit.
_MAX_PAGE = 200


def create_app(
    session_factory: sessionmaker[OrmSession],
    config: AppConfig,
    *,
    config_dir: Path | None = None,
) -> FastAPI:
    """Build the FastAPI app. session_factory + config are injected so tests pass their own.

    `config_dir` locates config/suppression.yaml (defaults to MECK_CONFIG_DIR or ./config). The
    suppression list is held in a `SuppressionState` that RELOADS from disk on a short TTL (B4:
    config.suppression.reload_seconds), so a hand-edit takes effect at the serving boundary without
    a restart — even before a batch re-run. Serving-boundary suppression is applied at the SQL
    level on the owner list routes (so it holds across pagination) and is defence-in-depth on top
    of batch-time deletion (see api/suppression.py).
    """
    app = FastAPI(title="Mecklenburg Housing Analyzer", version="0.1.0")

    resolved_config_dir = config_dir or Path(env("MECK_CONFIG_DIR", "config") or "config")
    suppression_state = supp.SuppressionState(
        config.suppression,
        resolved_config_dir,
        reload_seconds=config.suppression.reload_seconds,
    )
    initial = suppression_state.current()
    if initial:
        log.info(
            "suppression.loaded",
            fingerprints=len(initial.fingerprints),
            parcels=len(initial.parcel_ids),
        )

    # CORS (BUG #7): the browser frontend runs on a different origin (e.g. :3000) from the API
    # (:8000), so without this a cross-origin fetch is blocked. Origins are config-driven (no
    # wildcard); the API serves only public aggregates and sends no credentials. Added before the
    # rate limiter so preflight OPTIONS requests are answered by CORS, not counted against limits.
    if config.cors.enabled:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=config.cors.allow_origins,
            allow_methods=config.cors.allow_methods,
            allow_headers=config.cors.allow_headers,
            allow_credentials=config.cors.allow_credentials,
        )

    # Rate limiting (H1). Middleware runs before every route; limits are config-driven.
    limiter = RateLimiter(config.rate_limit)
    app.add_middleware(RateLimitMiddleware, limiter=limiter)
    # B3: the in-memory limiter is only honest single-process. The ASGI server owns the true
    # worker count; `serve` passes it via MECK_WEB_CONCURRENCY so a multi-worker deploy warns
    # loudly here instead of silently under-enforcing the anti-enumeration guard.
    try:
        worker_count = int(env("MECK_WEB_CONCURRENCY", "1") or "1")
    except ValueError:
        worker_count = 1
    warn_if_multiprocess(config.rate_limit, worker_count, log)

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/trends")
    def trends(
        area: str | None = Query(default=None, description="ZIP or neighborhood; omit for all"),
        metric: str | None = Query(
            default=None, description="price_per_sqft|sales_volume|velocity"
        ),
    ) -> dict[str, object]:
        """Return {buckets, accumulation, areas} (handoff §4a). Reads derived tables only.

        `buckets`: one row per (area x period x metric), camelCased for the client.
        `accumulation`: net-parcels-gained/lost per masked owner over the window. This needs the
          Register-of-Deeds buy/sell chain, which v1 does not ingest (deeds deferred), so v1
          returns an EMPTY list rather than a proxy — keeping the flow chart honest.
        `areas`: distinct areas present, for the client's area selector.
        """
        # Small-cell suppression READ-SIDE guard (legal review M3). Write-time suppression lives
        # in analytics/trends.py, but we ALSO enforce it here so that no under-threshold bucket
        # can ever be served — even if a stale or hand-edited trend_bucket row slipped below the
        # floor. This is a hard invariant: sampleSize is always >= min_sales_per_bucket on the wire.
        min_cell = config.trends.min_sales_per_bucket
        clauses = ["sample_size >= :min_cell"]
        params: dict[str, object] = {"min_cell": min_cell}
        if area:
            clauses.append("area = :area")
            params["area"] = area
        if metric:
            clauses.append("metric = :metric")
            params["metric"] = metric
        where = f"WHERE {' AND '.join(clauses)}"
        with session_factory() as session:
            rows = session.execute(
                text(
                    f"SELECT area, period, metric, value, sample_size FROM trend_bucket "
                    f"{where} ORDER BY area, metric, period"
                ),
                params,
            ).mappings()
            buckets = [
                {
                    "area": r["area"],
                    # v1 groups by ZIP only (config.trends.group_by); neighborhood is a §8 item.
                    "areaKind": "zip",
                    "period": r["period"],
                    "metric": r["metric"],
                    "value": r["value"],
                    "sampleSize": r["sample_size"],
                }
                for r in rows
                # Belt-and-suspenders: never emit a sub-threshold bucket even if the SQL floor is
                # ever loosened. (M3 invariant asserted in tests.)
                if r["sample_size"] >= min_cell
            ]
        areas = sorted({b["area"] for b in buckets})
        return {
            "disclaimer": DISCLAIMER,
            "buckets": buckets,
            # Deeds deferred (v1): no buy/sell chain to compute net accumulation from. Empty by
            # design; the deed-based flow lands in v2. See analytics/frequent_movers.py.
            "accumulation": [],
            "areas": areas,
        }

    @app.get("/api/trends/turnover")
    def turnover(
        area: str | None = Query(default=None, description="ZIP; omit for all areas"),
    ) -> dict[str, object]:
        """AGGREGATE turnover forecast + tenure distribution. No per-owner data (C3).

        This is the mission-aligned "prediction" surface: it estimates, per ZIP, the SHARE of homes
        likely to change hands in the next year — never when a specific person/family will move.
        `forecast` rows come from the precomputed turnover_forecast table (already small-cell
        suppressed at batch time via config.turnover.min_parcels_per_area). `tenure` is the coarse
        distribution of years-since-last-sale (how long homes have been held), computed as a
        non-identifying count histogram — the honest replacement for the single "0.0 years" number.
        SMALL-CELL PARITY: an area-filtered `tenure` is served ONLY for a ZIP that cleared the same
        floor (i.e. produced a forecast row); a below-floor ZIP gets an empty forecast AND empty
        tenure, so the two payload halves never disagree about what is suppressed.
        """
        from mecklenburg_housing.analytics.turnover import tenure_bands

        params: dict[str, object] = {}
        area_clause = ""
        if area:
            area_clause = "WHERE area = :area"
            params["area"] = area
        with session_factory() as session:
            rows = session.execute(
                text(
                    f"""
                    SELECT area, parcel_base, observed_annual_rate, baseline_annual_rate,
                           projected_annual_rate, projected_sales, sample_size
                    FROM turnover_forecast {area_clause}
                    ORDER BY projected_annual_rate DESC, area
                    """
                ),
                params,
            ).mappings()
            forecast = [
                {
                    "area": r["area"],
                    "areaKind": "zip",
                    "parcelBase": r["parcel_base"],
                    "observedAnnualRate": r["observed_annual_rate"],
                    "baselineAnnualRate": r["baseline_annual_rate"],
                    "projectedAnnualRate": r["projected_annual_rate"],
                    "projectedSales": r["projected_sales"],
                    "sampleSize": r["sample_size"],
                }
                for r in rows
            ]

            # Tenure histogram computed in SQL (one aggregate pass, no per-row fetch) from the derived
            # recent_mover_flag table (INDIVIDUAL residential homes with a recorded sale). Bands come
            # from config so labels match the pure tenure_histogram() exactly.
            # SMALL-CELL FLOOR: the county-wide (no-area) histogram is inherently large, but a
            # per-ZIP one is not — so we only compute an area-filtered tenure when that ZIP cleared
            # the forecast floor (i.e. `forecast` is non-empty). Otherwise tenure stays empty, matching
            # the suppressed forecast half (parity with the M3 small-cell guard on /api/trends).
            tenure: list[dict[str, object]] = []
            if not area or forecast:
                bands = tenure_bands(config.turnover.tenure_edges)
                select_cols = []
                hist_params: dict[str, object] = {}
                for i, (_label, lo, hi) in enumerate(bands):
                    if hi is None:
                        cond = f"years_since_sale >= :lo{i}"
                        hist_params[f"lo{i}"] = lo
                    else:
                        cond = f"years_since_sale >= :lo{i} AND years_since_sale < :hi{i}"
                        hist_params[f"lo{i}"] = lo
                        hist_params[f"hi{i}"] = hi
                    select_cols.append(f"SUM(CASE WHEN {cond} THEN 1 ELSE 0 END) AS b{i}")
                tenure_area_clause = ""
                if area:
                    # Tenure by area needs the parcel's situs ZIP; recent_mover_flag joins
                    # owner_parcel (same fingerprint+parcel) for it. Omitted-area path skips the join.
                    tenure_area_clause = (
                        "JOIN owner_parcel op ON op.fingerprint = r.fingerprint "
                        "AND op.parcel_id = r.parcel_id AND op.situs_zip = :tarea"
                    )
                    hist_params["tarea"] = area
                hist_row = session.execute(
                    text(
                        f"SELECT {', '.join(select_cols)} "
                        f"FROM recent_mover_flag r {tenure_area_clause} "
                        "WHERE r.years_since_sale >= 0"
                    ),
                    hist_params,
                ).mappings().first()
                tenure = [
                    {
                        "label": label,
                        "lower": lo,
                        "upper": hi,
                        "count": int((hist_row[f"b{i}"] if hist_row else 0) or 0),
                    }
                    for i, (label, lo, hi) in enumerate(bands)
                ]
        areas = sorted({f["area"] for f in forecast})
        return {
            "disclaimer": DISCLAIMER,
            "method_note": (
                "AGGREGATE forecast only. `projectedAnnualRate` is a naive base-rate estimate of the "
                "SHARE of an area's homes likely to sell in the next year — a blend of the recent "
                "observed turnover rate and a longer-run average. It is NOT a machine-learned model "
                "and NOT a prediction about any individual person, household, or parcel (that is barred "
                "by the no-reverse-search guardrail and unsupportable by v1 data). A real hold-time "
                "(survival) model arrives with Register of Deeds history in v2. "
                "FAIR HOUSING: this forecast is a description of aggregate market activity, not a "
                "recommendation. It must not be used to target, solicit, or avoid any neighborhood in a "
                "manner that discriminates on the basis of race, color, national origin, religion, sex, "
                "familial status, or disability, or to induce sales through representations about the "
                "composition of a neighborhood (Fair Housing Act, 42 U.S.C. §3604). "
                "LIMITATIONS: multi-unit/condo parcels that share a PID count as a single home in v1 "
                "(both the housing-stock denominator and the sale count), so turnover is understated in "
                "condo-dense areas. The tenure distribution covers individually-owned residential homes "
                "with a recorded sale, not the full housing stock."
            ),
            "forecast": forecast,
            "tenure": tenure,
            "areas": areas,
        }

    @app.get("/api/owners/multi")
    def owners_multi(
        tier: str | None = Query(default=None, description="2|3-5|6+; omit for all tiers"),
        include_entities: bool = Query(
            default=False, description="default INDIVIDUAL only (§3)"
        ),
        limit: int = Query(default=50, ge=1, le=_MAX_PAGE),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, object]:
        """Multi-home flags. Aggregate summary leads; names ALWAYS masked here (§6, D7).

        NO REVERSE-SEARCH-BY-PERSON (legal review C3). This route takes NO name/person/fingerprint
        input — you cannot ask it "show me this person's holdings". It emits only the MINIMUM the
        multi-home feature needs per owner: tier + parcel COUNT + masked name + two aggregate stats
        (total assessed value, geographic spread). It intentionally does NOT return a
        parcel-by-parcel enumeration or any linkable per-person dossier keyed by ownerId. If the
        map needs to highlight a multi-owner's parcels, that is served as PARCELS via
        /api/parcels/geo (geometry + flags, no ownerId, no person->parcels join) — not here.

        No reveal on this route: unmasking is single-row only, via POST
        /api/owners/{ownerId}/reveal.
        """
        suppressed = suppression_state.current()
        with session_factory() as session:
            entity_filter = "" if include_entities else "AND o.entity_type = 'INDIVIDUAL'"
            tier_filter = ""
            params: dict[str, object] = {"limit": limit, "offset": offset}
            if tier:
                tier_filter = "AND m.tier = :tier"
                params["tier"] = tier

            # Serving-boundary suppression (C2/B4): exclude suppressed owners at the SQL level so a
            # suppressed owner never appears on ANY page — the old post-LIMIT filter let a suppressed
            # owner on a later page through. owner_id_sql_filter mutates `params` and returns a
            # NOT IN fragment (empty when nothing is suppressed).
            supp_filter = supp.owner_id_sql_filter(suppressed, params)

            paged_query = text(
                f"""
                SELECT o.owner_id, o.normalized_name, o.entity_type, m.tier,
                       m.parcel_count, m.total_assessed_value, m.geographic_spread
                FROM multi_home_flag m JOIN owner o USING (fingerprint)
                WHERE 1=1 {entity_filter} {tier_filter} {supp_filter}
                ORDER BY m.parcel_count DESC, o.owner_id
                LIMIT :limit OFFSET :offset
                """
            )
            if supp_filter:
                paged_query = paged_query.bindparams(
                    bindparam("suppressed_oids", expanding=True)
                )

            # Aggregate-first: tier histogram leads the payload (handoff §6). Note (R3): this
            # coarse histogram is NOT re-filtered for suppression — a single suppressed owner cannot
            # be inferred from a per-tier count. The disclaimer/docs do not claim otherwise.
            summary = session.execute(
                text(
                    f"""
                    SELECT m.tier, COUNT(*) AS n
                    FROM multi_home_flag m JOIN owner o USING (fingerprint)
                    WHERE 1=1 {entity_filter}
                    GROUP BY m.tier ORDER BY m.tier
                    """
                )
            ).mappings()
            tier_counts = {r["tier"]: r["n"] for r in summary}

            rows = session.execute(paged_query, params).mappings()
            owners = [
                {
                    # `ownerId` is the OPAQUE hash (BUG #6), never the raw name|address fingerprint.
                    "ownerId": r["owner_id"],
                    "ownerMasked": mask_owner_name(r["normalized_name"]),
                    "entityType": r["entity_type"],
                    "tier": r["tier"],
                    "parcelCount": r["parcel_count"],
                    "totalAssessedValue": r["total_assessed_value"],
                    "geographicSpread": r["geographic_spread"],
                }
                for r in rows
            ]
        # Belt-and-suspenders: also drop any suppressed owner post-fetch (covers the empty-filter
        # path and any row shape the SQL guard missed). SQL-level filtering above is the real fix.
        owners = supp.filter_owner_rows(owners, suppressed)
        return {
            "disclaimer": DISCLAIMER,
            "summary": {"by_tier": tier_counts},
            "owners": owners,
        }

    @app.get("/api/owners/movers")
    def owners_movers(
        recent_only: bool = Query(
            default=True, description="only recent single-sale movers by default"
        ),
        limit: int = Query(default=50, ge=1, le=_MAX_PAGE),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, object]:
        """v1 RECENT single-sale movers (CAMA last-sale-date). NOT hold-time (deeds are v2).

        One row per owner fingerprint. `recentSaleCount` counts that owner's parcels whose most-
        recent sale falls inside the recent window; `flagged` is true when any do. `yearsSinceLastSale`
        is the owner's most-recent sale across their parcels. Every payload is labeled a v1 proxy
        so no one reads it as move-frequency or verified hold time. Names ALWAYS masked here.
        """
        suppressed = suppression_state.current()
        with session_factory() as session:
            # Portable aggregates (no BOOL_OR / FILTER): work on both Postgres and the SQLite
            # used in the API unit tests. is_recent is 0/1, so MAX() acts as boolean-or and
            # SUM() counts recent sales.
            summary = (
                session.execute(
                    text(
                        "SELECT SUM(CASE WHEN is_recent THEN 1 ELSE 0 END) AS recent, "
                        "COUNT(*) AS total "
                        "FROM recent_mover_flag r JOIN owner o USING (fingerprint) "
                        "WHERE o.entity_type = 'INDIVIDUAL'"
                    )
                )
                .mappings()
                .one()
            )
            # Aggregate per owner: the wire contract is one row per fingerprint, not per parcel.
            having = (
                "HAVING MAX(CASE WHEN r.is_recent THEN 1 ELSE 0 END) = 1" if recent_only else ""
            )
            params = {"limit": limit, "offset": offset}
            # C2/B4: SQL-level suppression so a suppressed owner is absent from every page.
            supp_filter = supp.owner_id_sql_filter(suppressed, params)
            # R5: filter out negative years_since_sale (future-dated bad source rows) so a bad row
            # can't sort to the TOP of "most recent movers" via the ASC ordering. A negative value
            # means the sale date is in the future — clamp it out of the ordered set entirely.
            movers_query = text(
                f"""
                SELECT o.owner_id,
                       o.normalized_name,
                       o.entity_type,
                       MIN(r.years_since_sale) AS years_since_last_sale,
                       MAX(r.recent_sale) AS last_sale_date,
                       SUM(CASE WHEN r.is_recent THEN 1 ELSE 0 END) AS recent_sale_count,
                       MAX(CASE WHEN r.is_recent THEN 1 ELSE 0 END) AS flagged
                FROM recent_mover_flag r JOIN owner o USING (fingerprint)
                WHERE o.entity_type = 'INDIVIDUAL' AND r.years_since_sale >= 0 {supp_filter}
                GROUP BY o.owner_id, o.normalized_name, o.entity_type
                {having}
                ORDER BY years_since_last_sale ASC, o.owner_id
                LIMIT :limit OFFSET :offset
                """
            )
            if supp_filter:
                movers_query = movers_query.bindparams(
                    bindparam("suppressed_oids", expanding=True)
                )
            rows = session.execute(movers_query, params).mappings()
            movers = [
                {
                    # `ownerId` is the OPAQUE hash (BUG #6), never the raw name|address fingerprint.
                    "ownerId": r["owner_id"],
                    "ownerMasked": mask_owner_name(r["normalized_name"]),
                    "entityType": r["entity_type"],
                    "flagged": bool(r["flagged"]),
                    "yearsSinceLastSale": r["years_since_last_sale"],
                    # Last-sale MONTH (YYYY-MM). The UI shows this instead of collapsing a days-old
                    # sale to "0.0 years" — the metric was correct but unreadable at the top of the
                    # freshest-first list. Coarsened to month on the wire (data minimization, legal
                    # review): the UI only renders month/year, and month precision alongside a masked
                    # name avoids exposing an exact sale day. `recent_sale` is a DATE (or ISO string on
                    # SQLite); the first 7 chars are YYYY-MM in both cases.
                    "lastSaleMonth": str(r["last_sale_date"])[:7] if r["last_sale_date"] else None,
                    "recentSaleCount": r["recent_sale_count"],
                }
                for r in rows
            ]
        # Serving-boundary suppression (C2), same as /multi.
        movers = supp.filter_owner_rows(movers, suppressed)
        return {
            "disclaimer": DISCLAIMER,
            "method_note": (
                "v1 proxy: 'recent single-sale movers' derived from the parcel's most-recent "
                "sale date only. This is NOT hold-time or move-frequency — that requires "
                "Register of Deeds history (deferred to v2)."
            ),
            "summary": {"recent": summary["recent"], "total": summary["total"]},
            "movers": movers,
        }

    @app.post("/api/owners/{owner_id}/reveal")
    def reveal_owner(owner_id: str, request: Request) -> dict[str, str]:
        """Unmask EXACTLY ONE owner name (handoff §6, D7). The only route that returns raw PII.

        Single-row by construction: the path carries one ownerId (fingerprint) and the response
        carries one name. There is no way to widen this to a list — that is the guardrail. Gated
        by config.pii.allow_reveal_toggle; 404 for an unknown ownerId so we never confirm or leak
        which fingerprints exist beyond what the caller already holds.

        Suppression (C2): a suppressed (opt-out / takedown) owner is NEVER revealable — we return
        404 exactly as for an unknown owner, so the reveal path can't be used to confirm a
        suppressed person exists. Reveal is the only PII path, so it must honor suppression too.

        Audit (H2): every reveal is logged as a structured `reveal.audit` event with who (client
        IP), when (event timestamp), and which ownerId — including denied attempts. The RAW name
        is never logged; only the opaque ownerId, so the audit trail carries no extra PII. The
        client IP is proxy-aware (B2): behind a trusted proxy it is the real client IP from the
        forwarded header, not the collapsed proxy IP that would make the audit useless.
        """
        client_ip = client_identity(request, config.rate_limit.trusted_proxy)
        if not config.pii.allow_reveal_toggle:
            log.info("reveal.audit", owner_id=owner_id, client=client_ip, outcome="disabled")
            raise HTTPException(status_code=403, detail="single-row reveal is disabled")
        if supp.is_owner_suppressed(owner_id, suppression_state.current()):
            # Treat like unknown: do not confirm the suppressed owner exists.
            log.info("reveal.audit", owner_id=owner_id, client=client_ip, outcome="suppressed")
            raise HTTPException(status_code=404, detail="owner not found")
        with session_factory() as session:
            # Look up by the OPAQUE hash the client echoes back (BUG #6). The raw fingerprint
            # (name + mailing address) never leaves the server, so the client only ever holds
            # this hash; the server-side owner.owner_id index maps it back to the one name.
            row = session.execute(
                text("SELECT normalized_name FROM owner WHERE owner_id = :owner_id"),
                {"owner_id": owner_id},
            ).mappings().first()
        if row is None:
            log.info("reveal.audit", owner_id=owner_id, client=client_ip, outcome="not_found")
            raise HTTPException(status_code=404, detail="owner not found")
        log.info("reveal.audit", owner_id=owner_id, client=client_ip, outcome="revealed")
        return {"ownerId": owner_id, "ownerFull": row["normalized_name"]}

    @app.get("/api/parcels/geo")
    def parcels_geo(
        bbox: str | None = Query(
            default=None, description="minLon,minLat,maxLon,maxLat filter"
        ),
        limit: int = Query(default=2000, ge=1, le=10000),
    ) -> dict[str, object]:
        """Parcel GeoJSON (EPSG:4326) joined to flags for the map. No raw PII on any feature."""
        params: dict[str, object] = {"limit": limit}
        bbox_filter = ""
        if bbox:
            try:
                min_lon, min_lat, max_lon, max_lat = (float(x) for x in bbox.split(","))
            except ValueError as exc:
                raise HTTPException(
                    status_code=400, detail="bbox must be 'minLon,minLat,maxLon,maxLat'"
                ) from exc
            bbox_filter = (
                "WHERE p.geom && ST_MakeEnvelope("
                ":min_lon, :min_lat, :max_lon, :max_lat, 4326)"
            )
            params.update(
                {
                    "min_lon": min_lon,
                    "min_lat": min_lat,
                    "max_lon": max_lon,
                    "max_lat": max_lat,
                }
            )
        suppressed = suppression_state.current()
        with session_factory() as session:
            # NIT: `pricePerSqft` is always NULL in v1 (no sqft source), so the trend_bucket JOIN
            # that used to populate it was dropped — it added query cost and implied a value we
            # never have. The property stays on the wire as an explicit `null` (documented v1 gap),
            # so the frontend contract is unchanged.
            rows = session.execute(
                text(
                    f"""
                    SELECT p.parcel_id,
                           ST_AsGeoJSON(p.geom) AS geojson,
                           o.entity_type,
                           m.tier AS multi_home_tier,
                           (mv.fingerprint IS NOT NULL) AS mover_flagged
                    FROM staging_parcel p
                    LEFT JOIN multi_home_parcel mp ON mp.parcel_id = p.parcel_id
                    LEFT JOIN multi_home_flag m ON m.fingerprint = mp.fingerprint
                    LEFT JOIN owner o ON o.fingerprint = mp.fingerprint
                    LEFT JOIN (
                        SELECT DISTINCT fingerprint, parcel_id
                        FROM recent_mover_flag WHERE is_recent = TRUE
                    ) mv ON mv.parcel_id = p.parcel_id
                    {bbox_filter}
                    LIMIT :limit
                    """
                ),
                params,
            ).mappings()
            features = _to_features(rows)
            # R1: resolve suppressed OWNERS (by ownerId hash) to their parcel_ids so an owner
            # takedown also removes that owner's parcels from the map between batch runs — not just
            # PID takedowns. Done in-session so the owner_parcel join is available.
            owner_parcels = supp.resolve_fingerprints_to_parcels(session, suppressed)
        # Serving-boundary suppression (C2/R1): drop features whose PID is a suppressed PID OR a
        # parcel of a suppressed owner. Belt-and-suspenders over batch-time staging_parcel deletion,
        # in case a takedown lands between pipeline runs.
        features = supp.filter_features(
            features, suppressed, extra_parcel_ids=owner_parcels
        )
        return {"type": "FeatureCollection", "disclaimer": DISCLAIMER, "features": features}

    return app


def _to_features(rows: Any) -> list[dict[str, object]]:
    import json

    features: list[dict[str, object]] = []
    for r in rows:
        if not r["geojson"]:
            continue
        features.append(
            {
                "type": "Feature",
                "geometry": json.loads(r["geojson"]),
                "properties": {
                    "parcelId": r["parcel_id"],
                    # entityType defaults to INDIVIDUAL when a parcel has no resolved owner join
                    # (e.g. geometry with no CAMA match) so the map's entity filter stays defined.
                    "entityType": r["entity_type"] or "INDIVIDUAL",
                    "multiHomeTier": r["multi_home_tier"],
                    "moverFlagged": bool(r["mover_flagged"]),
                    # Always null in v1 (no sqft source). Kept on the wire as an explicit,
                    # documented v1 gap so the frontend contract is stable when v2 adds sqft.
                    "pricePerSqft": None,
                },
            }
        )
    return features
