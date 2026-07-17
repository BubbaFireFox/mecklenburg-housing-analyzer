"""Smoke tests: the committed config parses and carries the handoff §4 documented thresholds."""

from __future__ import annotations

from mecklenburg_housing.config import AppConfig


def test_config_loads(config: AppConfig) -> None:
    assert config.frequent_mover.median_hold_years == 5  # handoff §4c default X
    assert config.frequent_mover.min_transactions >= 3  # handoff §4c
    labels = [t.label for t in config.multi_home.tiers]
    assert labels == ["2", "3-5", "6+"]  # handoff §4b tiers


def test_pii_masking_default_on(config: AppConfig) -> None:
    # Handoff §6: mask-by-default, no unauthenticated bulk owner list.
    assert config.pii.mask_owner_names_by_default is True
    assert config.pii.disallow_unauthenticated_bulk is True


def test_fuzzy_match_off_by_default(config: AppConfig) -> None:
    # Handoff §3.3: fuzzy near-duplicate matching is an extension, off by default.
    assert config.identity.fuzzy_match.enabled is False


def test_public_launch_config_present(config: AppConfig) -> None:
    # Legal review C2 + H1: suppression and rate-limit config parse with committed values.
    assert config.suppression.enabled is True
    assert config.suppression.path == "suppression.yaml"
    assert config.rate_limit.enabled is True
    # Reveal (the PII path) is the strictest tier.
    from mecklenburg_housing.api.ratelimit import parse_rate

    reveal_n, _ = parse_rate(config.rate_limit.reveal)
    listing_n, _ = parse_rate(config.rate_limit.listing)
    assert reveal_n <= listing_n


def test_cors_config_present(config: AppConfig) -> None:
    # BUG #7: CORS is enabled with an explicit (non-wildcard) frontend origin.
    assert config.cors.enabled is True
    assert "http://localhost:3000" in config.cors.allow_origins
    assert "*" not in config.cors.allow_origins  # no wildcard origin


def test_ratelimit_single_process_and_trusted_proxy_config(config: AppConfig) -> None:
    # B3: the honest single-process constraint is recorded in config (default true).
    assert config.rate_limit.single_process_only is True
    # B2: trusted-proxy handling defaults to OFF (forwarded headers ignored) — the safe default.
    assert config.rate_limit.trusted_proxy.enabled is False
    assert config.rate_limit.trusted_proxy.trusted_cidrs == []


def test_suppression_reload_ttl_config(config: AppConfig) -> None:
    # B4: the serving-side suppression list reloads on a short TTL (> 0 means reload is on).
    assert config.suppression.reload_seconds > 0


def test_owner_id_column_is_unique() -> None:
    # NIT: reveal does `WHERE owner_id = ...` + `.first()`; a duplicate owner_id would silently pick
    # one. The model must declare owner_id UNIQUE so a collision fails loudly at insert time.
    from mecklenburg_housing.db.models import Owner

    assert Owner.__table__.c.owner_id.unique is True


def test_dotenv_is_loaded_and_does_not_override_real_env(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """BUG #8: load_env_file reads .env into os.environ, without clobbering an already-set var."""
    import mecklenburg_housing.config as cfgmod

    # Write a .env in a temp cwd and run from there so load_dotenv finds it.
    (tmp_path / ".env").write_text(
        "MECK_TEST_ONLY_VAR=from_dotenv\nMECK_TEST_PRESET=from_dotenv\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    # A var already in the real environment must win over the .env value.
    monkeypatch.setenv("MECK_TEST_PRESET", "from_real_env")
    # Force a fresh load for this test.
    monkeypatch.setattr(cfgmod, "_DOTENV_LOADED", False)
    monkeypatch.delenv("MECK_TEST_ONLY_VAR", raising=False)

    assert cfgmod.env("MECK_TEST_ONLY_VAR") == "from_dotenv"  # picked up from .env
    assert cfgmod.env("MECK_TEST_PRESET") == "from_real_env"  # real env not overridden
