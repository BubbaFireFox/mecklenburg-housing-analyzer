"""Lightweight, dependency-free per-client rate limiting (legal review H1).

Why hand-rolled: slowapi/limits pull in Redis-oriented machinery and an extra dep; for a
single-process read API a small in-memory token bucket is enough and keeps the offline test
suite dependency-free. If this ever runs multi-process, swap the store for Redis behind the same
`RateLimiter` interface — the routes don't change.

Posture (mission): these limits exist to stop ENUMERATION of the owner list and hammering of the
single-row reveal (the only PII path). They are a privacy guard, not an engagement lever — there
is no "unlock more by waiting" dynamic, just a hard ceiling per client per window. Limits are
config-driven (config.rate_limit), so tuning them never touches code.

Client identity is the request's source IP (see `client_identity`). Behind a proxy/CDN,
`request.client.host` is the PROXY's IP, so identity is derived from a forwarded header ONLY when
the immediate peer is a configured trusted proxy (B2) — never from an unconditionally-trusted
header, which an attacker could spoof to mint a fresh identity per request. We intentionally do
NOT identify clients by any account/cookie — the API is anonymous by design.

STORE (B3): the token buckets are IN-MEMORY and PER-PROCESS. This is honest only for a
SINGLE-PROCESS deploy — multiple workers/replicas each keep their own buckets, multiplying every
limit by the worker count and resetting on restart. Run one process, or swap the store for Redis
behind this same `RateLimiter` interface (the routes don't change). `warn_if_multiprocess` surfaces
the constraint loudly at startup.
"""

from __future__ import annotations

import ipaddress
import threading
import time

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response
from starlette.types import ASGIApp

from mecklenburg_housing.config import RateLimitConfig, TrustedProxyConfig

_PERIODS = {"second": 1.0, "minute": 60.0, "hour": 3600.0}


_PERIOD_ALIASES = {
    "sec": "second",
    "secs": "second",
    "seconds": "second",
    "min": "minute",
    "mins": "minute",
    "minutes": "minute",
    "hr": "hour",
    "hrs": "hour",
    "hours": "hour",
}


def parse_rate(rate: str) -> tuple[int, float]:
    """Parse an "N/period" string into (limit, window_seconds). Raises on a bad spec.

    Accepts singular/plural/abbreviated windows: "10/minute", "10/min", "10/minutes".
    """
    count_str, sep, period_raw = rate.partition("/")
    if not sep:
        raise ValueError(f"rate {rate!r} must be 'N/period' (e.g. '10/minute')")
    period = period_raw.strip().lower()
    period = _PERIOD_ALIASES.get(period, period)
    if period not in _PERIODS:
        raise ValueError(f"unrecognized rate window in {rate!r} (use second|minute|hour)")
    return int(count_str.strip()), _PERIODS[period]


def _peer_is_trusted(peer: str | None, trusted_cidrs: list[str]) -> bool:
    """True if the immediate peer IP falls inside any configured trusted-proxy CIDR.

    A malformed peer or CIDR is treated as UNtrusted (fail closed) — we never widen trust on a
    parse error.
    """
    if not peer:
        return False
    try:
        addr = ipaddress.ip_address(peer)
    except ValueError:
        return False
    for cidr in trusted_cidrs:
        try:
            if addr in ipaddress.ip_network(cidr, strict=False):
                return True
        except ValueError:
            continue
    return False


def client_identity(request: Request, proxy: TrustedProxyConfig) -> str:
    """Resolve the client identity used by BOTH the rate limiter and the reveal audit (B2).

    Rules:
      - Default / proxy disabled: identity is `request.client.host` (the direct peer).
      - Proxy enabled AND the direct peer is in `trusted_cidrs`: identity is the client IP from the
        configured forwarded header. For X-Forwarded-For that is the LEFTMOST entry (the original
        client; the proxy chain appends its own hops to the right).
      - Proxy enabled but the direct peer is NOT trusted: the header is IGNORED (a spoofed XFF from
        an untrusted source must never be honored) and identity falls back to the direct peer.

    This keeps anti-enumeration per-client behind a proxy without letting an attacker spoof a fresh
    IP per request to escape the limit or poison the reveal audit trail.
    """
    peer = request.client.host if request.client else None
    if proxy.enabled and _peer_is_trusted(peer, proxy.trusted_cidrs):
        raw = request.headers.get(proxy.header)
        if raw:
            # XFF is "client, proxy1, proxy2, ..."; the original client is the leftmost entry.
            forwarded = raw.split(",")[0].strip()
            if forwarded:
                return forwarded
    return peer or "unknown"


class _Bucket:
    """A single client's token bucket for one limit tier."""

    __slots__ = ("tokens", "updated")

    def __init__(self, tokens: float, updated: float) -> None:
        self.tokens = tokens
        self.updated = updated


class RateLimiter:
    """In-memory token-bucket limiter keyed by (client, tier).

    Each tier has a capacity (limit) and refills continuously over its window. `allow` returns
    False once a client drains the bucket, until enough time passes to refill a token. Thread-safe
    so it works under uvicorn's threadpool for sync routes.
    """

    def __init__(self, cfg: RateLimitConfig) -> None:
        self._enabled = cfg.enabled
        self._tiers: dict[str, tuple[int, float]] = {
            "default": parse_rate(cfg.default),
            "reveal": parse_rate(cfg.reveal),
            "listing": parse_rate(cfg.listing),
        }
        # B2: how to derive the real client IP behind a proxy. Exposed so the app can share the
        # SAME identity logic between the limiter and the reveal audit.
        self.trusted_proxy = cfg.trusted_proxy
        self._buckets: dict[tuple[str, str], _Bucket] = {}
        self._lock = threading.Lock()

    def allow(self, client: str, tier: str) -> bool:
        """Consume one token for (client, tier). True if allowed, False if the bucket is empty."""
        if not self._enabled:
            return True
        limit, window = self._tiers.get(tier, self._tiers["default"])
        refill_per_sec = limit / window
        now = time.monotonic()
        key = (client, tier)
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = _Bucket(tokens=float(limit), updated=now)
                self._buckets[key] = bucket
            # Refill based on elapsed time, capped at the limit.
            elapsed = now - bucket.updated
            bucket.tokens = min(float(limit), bucket.tokens + elapsed * refill_per_sec)
            bucket.updated = now
            if bucket.tokens >= 1.0:
                bucket.tokens -= 1.0
                return True
            return False


# Which tier each route falls into. Reveal is strictest; the enumerable list routes share the
# "listing" tier; everything else gets the default backstop.
_ROUTE_TIERS: dict[str, str] = {
    "/api/owners/multi": "listing",
    "/api/owners/movers": "listing",
    "/api/trends": "listing",
    "/api/parcels/geo": "listing",
}


def _tier_for(path: str, method: str) -> str:
    if method == "POST" and path.endswith("/reveal"):
        return "reveal"
    return _ROUTE_TIERS.get(path, "default")


def warn_if_multiprocess(cfg: RateLimitConfig, worker_count: int, logger) -> None:  # type: ignore[no-untyped-def]
    """Emit a LOUD warning when the in-memory limiter is run under multiple workers (B3).

    The in-memory token bucket only enforces the configured limit if serving is single-process.
    When `single_process_only` is set (the honest default) and more than one worker is detected,
    every limit is effectively multiplied by the worker count — so we warn at startup rather than
    silently under-enforcing an anti-enumeration guard. Callers pass the observed worker count (the
    ASGI server knows it); we don't guess it here.
    """
    if cfg.enabled and cfg.single_process_only and worker_count > 1:
        logger.warning(
            "ratelimit.multiprocess_misconfigured",
            worker_count=worker_count,
            impact="in-memory limits are per-process; effective limit is multiplied by workers",
            fix="run a single worker, or swap in a shared (Redis) store behind RateLimiter",
        )


class RateLimitMiddleware(BaseHTTPMiddleware):
    """ASGI middleware that applies the token-bucket limiter per request.

    Returns 429 with a small JSON body on limit. The reveal path is matched by suffix so the
    path-parametered route (`/api/owners/{id}/reveal`) still gets the strict tier. Client identity
    is proxy-aware (B2) via `client_identity`, so behind a trusted proxy the real client IP — not
    the proxy IP — keys the bucket.
    """

    def __init__(self, app: ASGIApp, limiter: RateLimiter) -> None:
        super().__init__(app)
        self._limiter = limiter

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        client = client_identity(request, self._limiter.trusted_proxy)
        tier = _tier_for(request.url.path, request.method)
        if not self._limiter.allow(client, tier):
            return JSONResponse(
                status_code=429,
                content={"detail": "rate limit exceeded; slow down"},
                headers={"Retry-After": "1"},
            )
        return await call_next(request)
