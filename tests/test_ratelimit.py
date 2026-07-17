"""API rate limiting (legal review H1): anti-enumeration token bucket.

Tests the limiter unit directly (fast, deterministic) and the middleware end to end (a low
reveal limit returns 429 once drained). Limits are a privacy guard, not an engagement lever.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from mecklenburg_housing.api.app import create_app
from mecklenburg_housing.api.ratelimit import (
    RateLimiter,
    client_identity,
    parse_rate,
    warn_if_multiprocess,
)
from mecklenburg_housing.config import RateLimitConfig, TrustedProxyConfig
from mecklenburg_housing.resolve.owner_id import owner_id_for_fingerprint

OID_A = owner_id_for_fingerprint("fpA")


def test_parse_rate_variants() -> None:
    assert parse_rate("10/minute") == (10, 60.0)
    assert parse_rate("5/min") == (5, 60.0)
    assert parse_rate("2/second") == (2, 1.0)
    assert parse_rate("100/hour") == (100, 3600.0)


def test_parse_rate_rejects_bad_spec() -> None:
    with pytest.raises(ValueError):
        parse_rate("10")
    with pytest.raises(ValueError):
        parse_rate("10/fortnight")


def test_limiter_blocks_after_capacity() -> None:
    cfg = RateLimitConfig(enabled=True, default="120/minute", reveal="2/minute", listing="60/minute")
    limiter = RateLimiter(cfg)
    assert limiter.allow("1.2.3.4", "reveal") is True
    assert limiter.allow("1.2.3.4", "reveal") is True
    # Third call within the window drains the 2-token bucket.
    assert limiter.allow("1.2.3.4", "reveal") is False


def test_limiter_is_per_client() -> None:
    cfg = RateLimitConfig(enabled=True, default="120/minute", reveal="1/minute", listing="60/minute")
    limiter = RateLimiter(cfg)
    assert limiter.allow("a", "reveal") is True
    assert limiter.allow("a", "reveal") is False
    # A different client has its own bucket.
    assert limiter.allow("b", "reveal") is True


def test_disabled_limiter_never_blocks() -> None:
    cfg = RateLimitConfig(enabled=False, default="1/minute", reveal="1/minute", listing="1/minute")
    limiter = RateLimiter(cfg)
    for _ in range(50):
        assert limiter.allow("x", "reveal") is True


def _client_with_limit(config, reveal: str):  # type: ignore[no-untyped-def]
    # Rebuild config with a tight reveal limit but permissive listing so setup calls don't 429.
    limited = config.model_copy(
        update={
            "rate_limit": RateLimitConfig(
                enabled=True, default="1000/minute", reveal=reveal, listing="1000/minute"
            )
        }
    )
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
            text("INSERT INTO owner VALUES ('fpA', :oid, 'SMITH JOHN','INDIVIDUAL')"),
            {"oid": OID_A},
        )
    sessions = sessionmaker(bind=engine, future=True)
    return TestClient(create_app(sessions, limited))


def test_reveal_endpoint_rate_limited(config) -> None:  # type: ignore[no-untyped-def]
    client = _client_with_limit(config, reveal="3/minute")
    codes = [client.post(f"/api/owners/{OID_A}/reveal").status_code for _ in range(5)]
    # First 3 succeed (200), then the bucket drains and the rest are 429.
    assert codes[:3] == [200, 200, 200]
    assert 429 in codes[3:]


# --- B2: proxy-aware client identity (real client IP behind a trusted proxy) --------------


class _FakeRequest:
    """Minimal stand-in for a Starlette Request: a peer IP + headers.

    client_identity only touches request.client.host and request.headers, so this avoids spinning
    up a full ASGI request just to test IP derivation.
    """

    class _Client:
        def __init__(self, host: str) -> None:
            self.host = host

    def __init__(self, peer: str, headers: dict[str, str] | None = None) -> None:
        self.client = _FakeRequest._Client(peer)
        self.headers = headers or {}


def test_identity_ignores_forwarded_header_when_proxy_disabled() -> None:
    # Default posture: the forwarded header is NEVER trusted; identity is the direct peer.
    proxy = TrustedProxyConfig(enabled=False)
    req = _FakeRequest("203.0.113.9", {"x-forwarded-for": "1.2.3.4"})
    assert client_identity(req, proxy) == "203.0.113.9"


def test_identity_uses_xff_from_trusted_proxy() -> None:
    # Proxy enabled and the direct peer is in the trusted CIDR: identity is the leftmost XFF entry.
    proxy = TrustedProxyConfig(enabled=True, trusted_cidrs=["10.0.0.0/8"])
    req = _FakeRequest("10.1.2.3", {"x-forwarded-for": "198.51.100.7, 10.1.2.3"})
    assert client_identity(req, proxy) == "198.51.100.7"


def test_identity_ignores_spoofed_xff_from_untrusted_peer() -> None:
    # The direct peer is NOT in the trusted CIDR, so a spoofed XFF must be ignored — otherwise an
    # attacker could mint a fresh identity per request to escape the limiter / poison the audit.
    proxy = TrustedProxyConfig(enabled=True, trusted_cidrs=["10.0.0.0/8"])
    req = _FakeRequest("203.0.113.50", {"x-forwarded-for": "198.51.100.7"})
    assert client_identity(req, proxy) == "203.0.113.50"  # the real (untrusted) peer, not the spoof


def test_identity_x_real_ip_header_selectable() -> None:
    proxy = TrustedProxyConfig(enabled=True, trusted_cidrs=["10.0.0.0/8"], header="x-real-ip")
    req = _FakeRequest("10.0.0.1", {"x-real-ip": "198.51.100.7"})
    assert client_identity(req, proxy) == "198.51.100.7"


def test_identity_trusted_peer_but_no_header_falls_back_to_peer() -> None:
    proxy = TrustedProxyConfig(enabled=True, trusted_cidrs=["10.0.0.0/8"])
    req = _FakeRequest("10.0.0.1", {})  # trusted peer but no forwarded header present
    assert client_identity(req, proxy) == "10.0.0.1"


# --- B3: the in-memory limiter is swappable and warns on multi-process --------------------


def test_warn_if_multiprocess_emits_on_multiworker() -> None:
    from structlog.testing import capture_logs

    cfg = RateLimitConfig(enabled=True, single_process_only=True)
    with capture_logs() as logs:
        warn_if_multiprocess(cfg, worker_count=4, logger=__import__("structlog").get_logger())
    assert any(e.get("event") == "ratelimit.multiprocess_misconfigured" for e in logs)


def test_warn_if_multiprocess_silent_on_single_worker() -> None:
    from structlog.testing import capture_logs

    cfg = RateLimitConfig(enabled=True, single_process_only=True)
    with capture_logs() as logs:
        warn_if_multiprocess(cfg, worker_count=1, logger=__import__("structlog").get_logger())
    assert not any(e.get("event") == "ratelimit.multiprocess_misconfigured" for e in logs)


def test_limiter_exposes_swappable_store_interface() -> None:
    # B3 option (b): the limiter's identity/allow contract is stable, so a shared-store backend can
    # be dropped in behind the same interface. We assert the public surface the routes depend on.
    limiter = RateLimiter(RateLimitConfig(enabled=True))
    assert hasattr(limiter, "allow")  # (client, tier) -> bool
    assert hasattr(limiter, "trusted_proxy")  # identity derivation config
    assert limiter.allow("client-x", "reveal") is True
