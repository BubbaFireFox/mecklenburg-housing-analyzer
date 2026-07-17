"""Config + field-map loaders.

config.yaml holds the documented analytic thresholds (handoff §4 — these are constraints,
not magic numbers). The *_field_map.yaml files hold source-field -> logical-field mappings.
DB creds and service URLs come from the environment (.env), never from these files.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

# --- config.yaml schema (mirrors config/config.yaml; keep in sync) -----------------------


class Tier(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    label: str
    min: int
    max: int | None  # null => open-ended top tier


class MultiHomeConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    tiers: list[Tier]
    residential_only: bool = True


class FrequentMoverConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    median_hold_years: float = 5.0  # X in handoff §4c; configurable, default 5 (v2/deeds)
    min_transactions: int = Field(default=3, ge=1)  # >= 3 required for a meaningful median (v2)
    # v1: deeds deferred. A parcel whose most-recent sale is within this window is a "recent
    # single-sale mover" (a proxy, not hold-time). See analytics/frequent_movers.py.
    recent_sale_years: float = Field(default=3.0, gt=0)


class EntityFilterConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    entity_keywords: list[str]


class FuzzyMatchConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    enabled: bool = False  # EXTENSION, off by default (handoff §3.3)
    token_set_ratio_threshold: int = Field(default=90, ge=0, le=100)
    require_same_mailing_address: bool = True


class IdentityConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    suffixes: list[str]
    fuzzy_match: FuzzyMatchConfig


class TrendsConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    group_by: str = "zip"  # "zip" | "neighborhood" (neighborhood is a §8 open item)
    period: str = "month"  # "month" | "quarter"
    min_sales_per_bucket: int = 5


class TurnoverConfig(BaseModel):
    """Aggregate turnover-forecast thresholds (mission-aligned prediction, analytics/turnover.py).

    A per-AREA (ZIP) turnover rate — NEVER a per-owner one (C3). The forecast is a naive base rate:
    a `smoothing_weight` blend of the recent observed turnover rate (over `recent_window_years`)
    and a longer-run average (over `lookback_years`), projected over `projection_horizon_months`.
    Areas with fewer than `min_parcels_per_area` parcels are suppressed (small-cell). `tenure_edges`
    are the band boundaries for the aggregate years-since-last-sale histogram. All documented here,
    not hard-coded (D5).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    recent_window_years: float = Field(default=1.0, gt=0)  # trailing window for the observed rate
    lookback_years: float = Field(default=5.0, gt=0)  # window for the smoothed long-run base rate
    projection_horizon_months: int = Field(default=12, gt=0)  # forecast horizon
    smoothing_weight: float = Field(default=0.5, ge=0.0, le=1.0)  # weight on recent vs long-run
    min_parcels_per_area: int = Field(default=25, ge=1)  # small-cell: suppress tiny-denominator ZIPs
    tenure_edges: list[float] = Field(default_factory=lambda: [1.0, 3.0, 5.0, 10.0])  # histogram bands


class DeedsConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    conveyance_doc_types: list[str] = Field(default_factory=list)
    exclude_doc_types: list[str] = Field(default_factory=list)
    index_start: str = "1990-03-01"


class PiiConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    mask_owner_names_by_default: bool = True
    allow_reveal_toggle: bool = True
    disallow_unauthenticated_bulk: bool = True


class IngestConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    polaris_page_size: int = 3000  # = service maxRecordCount
    out_sr: int = 4326


class TrustedProxyConfig(BaseModel):
    """Trusted-proxy handling for deriving the real client IP (legal review B2).

    A public deployment sits behind a proxy/CDN, which makes `request.client.host` the PROXY's IP
    for every request — collapsing the rate-limiter and reveal-audit to one global bucket/identity.
    The real client IP is in an `X-Forwarded-For` / `X-Real-IP` header, but those headers are
    trivially SPOOFABLE, so we only trust them when the immediate peer (`request.client.host`) is
    in a configured trusted-proxy CIDR.

    `enabled: false` (the default) => headers are ALWAYS ignored; identity is `request.client.host`.
    Turn it on ONLY in a deployment where a known proxy/CDN sits in front, and list that proxy's
    egress ranges in `trusted_cidrs`. `header` selects which forwarded header to read; for XFF the
    real client is the LEFTMOST entry (we take it, then stop trusting the rest, which the proxy
    chain appends).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    enabled: bool = False
    trusted_cidrs: list[str] = Field(default_factory=list)
    header: str = "x-forwarded-for"  # "x-forwarded-for" | "x-real-ip"


class RateLimitConfig(BaseModel):
    """API rate limits (legal review H1). Config-driven so limits are tunable without a redeploy.

    Limits are a PRIVACY guard against enumeration, not an engagement lever (mission). `enabled`
    lets tests and local dev turn limiting off. Each limit is a slowapi-style string
    ("N/period", e.g. "10/minute"). `reveal` is the strictest because reveal is the only PII path;
    `listing` covers the enumerable owner/trend list routes.

    IMPORTANT (B3): the limiter store is IN-MEMORY and PER-PROCESS. Running more than one worker/
    replica multiplies every limit by the worker count and resets the buckets on each restart. A
    public deploy MUST run a single process (see README / ARCHITECTURE "Single-process constraint")
    or swap in a shared store behind the `RateLimiter` interface. `single_process_only` records
    that hard constraint so the app can warn loudly at startup.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    enabled: bool = True
    default: str = "120/minute"  # applied to every route as a backstop
    reveal: str = "10/minute"  # single-row reveal — strictest (PII path)
    listing: str = "60/minute"  # owner/trend list routes — anti-enumeration
    # B3: asserts the honest single-process constraint of the in-memory limiter. Kept True so a
    # misconfigured multi-worker deploy can be detected/warned at startup.
    single_process_only: bool = True
    # B2: trusted-proxy handling for real-client-IP derivation. Defaults off (headers ignored).
    trusted_proxy: TrustedProxyConfig = Field(default_factory=TrustedProxyConfig)


class CorsConfig(BaseModel):
    """Cross-origin policy for the browser frontend (BUG #7).

    The Next.js dashboard runs on a different origin (e.g. http://localhost:3000 in dev) from the
    FastAPI backend (:8000), so the browser needs an explicit CORS allow-list to call the API.
    This is config-driven (no hard-coded origins) so prod origins are set without a code change.
    We do NOT use a wildcard: the API serves only public aggregates, but an explicit allow-list is
    the honest, least-surprising default and keeps credentials handling sane.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    enabled: bool = True
    allow_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])
    allow_methods: list[str] = Field(default_factory=lambda: ["GET", "POST"])
    allow_headers: list[str] = Field(default_factory=lambda: ["*"])
    allow_credentials: bool = False  # the API is anonymous/aggregate; no cookies to send


class SuppressionConfig(BaseModel):
    """Address-confidentiality / opt-out + takedown suppression (legal review C2).

    Points at a YAML suppression list (default config/suppression.yaml). Entries are matched by
    owner FINGERPRINT (the opaque ownerId hash) and/or by parcel PID. At the SERVING boundary, a
    match removes the entity from every PER-OWNER output — the owner lists (SQL-filtered across all
    pages), the map geometry (by PID and by the owner's parcels), and the single-row reveal. The
    COARSE aggregates (tier histogram, ZIP-level trend buckets) are kept clean by BATCH-TIME
    deletion rather than a serving-time re-filter, since they carry no per-owner identity (R3).
    Batch time deletes the entity from the derived tables so it never reaches ANY served table —
    aggregates included. Suppression is removal, not soft-hide: there is no reveal path around it.

    `path` is resolved relative to the config directory when relative. `enabled` exists only so a
    deployment with no suppressions can skip the file load; it does NOT provide a bypass for
    already-listed entries at serving time — see suppression.load_suppression.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    enabled: bool = True
    path: str = "suppression.yaml"
    # B4: reload the serving-side suppression list from disk when the current snapshot is older
    # than this many seconds. So a hand-edit of suppression.yaml takes effect at the serving
    # boundary within this window WITHOUT a process restart (batch deletion still needs
    # `suppress-apply`). 0 reloads every call; a negative value disables reload (load-once).
    reload_seconds: float = 30.0


class AppConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    multi_home: MultiHomeConfig
    frequent_mover: FrequentMoverConfig
    entity_filter: EntityFilterConfig
    identity: IdentityConfig
    trends: TrendsConfig
    # Aggregate turnover forecast (mission-aligned prediction). Default-supplied so an older
    # config.yaml still validates; config/config.yaml carries explicit, commented values (D5).
    turnover: TurnoverConfig = Field(default_factory=TurnoverConfig)
    deeds: DeedsConfig
    pii: PiiConfig
    ingest: IngestConfig
    # New for the public launch. Defaults are supplied so an older config.yaml still validates,
    # but config/config.yaml carries explicit, commented values (D5: no magic numbers).
    rate_limit: RateLimitConfig = Field(default_factory=RateLimitConfig)
    suppression: SuppressionConfig = Field(default_factory=SuppressionConfig)
    cors: CorsConfig = Field(default_factory=CorsConfig)


# --- loaders -----------------------------------------------------------------------------


def load_config(path: Path) -> AppConfig:
    """Load and validate config/config.yaml."""
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return AppConfig.model_validate(raw)


def load_field_map(path: Path) -> dict[str, Any]:
    """Load a *_field_map.yaml as a plain dict.

    Field maps stay loosely typed on purpose: the CAMA/deeds maps carry TODO placeholders
    until the real schemas are confirmed, so a strict model would reject valid in-progress
    files. TODO: tighten to a pydantic model once the CAMA scout + deeds sample land.
    """
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


_DOTENV_LOADED = False


def load_env_file() -> None:
    """Load .env into os.environ once (BUG #8).

    python-dotenv is a dependency but nothing called it, so MECK_DATABASE_URL (and other .env
    settings) were never picked up unless already exported. We load it lazily and ONCE, and we do
    NOT override variables already set in the real environment (os.environ wins over .env), so
    container/CI env vars keep precedence. Safe to call repeatedly.
    """
    global _DOTENV_LOADED
    if _DOTENV_LOADED:
        return
    try:
        from dotenv import find_dotenv, load_dotenv
    except ImportError:  # python-dotenv is a declared dep; degrade gracefully if absent
        _DOTENV_LOADED = True
        return
    # usecwd=True: resolve .env from the current working directory (the project root the CLI/app
    # runs from), not from the installed package location. override=False so real env vars win.
    dotenv_path = find_dotenv(usecwd=True)
    if dotenv_path:
        load_dotenv(dotenv_path, override=False)
    _DOTENV_LOADED = True


def env(name: str, default: str | None = None) -> str | None:
    """Thin explicit env reader for DB URL / service overrides (loaded from .env).

    Ensures .env is loaded first (BUG #8) so a fresh process picks up MECK_DATABASE_URL from the
    file without the caller having to export it.
    """
    load_env_file()
    return os.environ.get(name, default)
