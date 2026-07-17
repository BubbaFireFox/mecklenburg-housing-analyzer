"""Shared test fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

from mecklenburg_housing.config import AppConfig, load_config

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def config() -> AppConfig:
    """The committed config/config.yaml, parsed. Lets tests assert the documented thresholds."""
    return load_config(REPO_ROOT / "config" / "config.yaml")
