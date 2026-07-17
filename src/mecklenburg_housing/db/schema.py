"""Schema bootstrap. v1 uses create_all (single greenfield DB); Alembic deferred until needed."""

from __future__ import annotations

from sqlalchemy import Engine, text

from mecklenburg_housing.db.models import Base


def enable_postgis(engine: Engine) -> None:
    """Enable the PostGIS extension. Idempotent. Requires superuser on first run."""
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS postgis"))


def create_all(engine: Engine) -> None:
    """Create all staging + derived tables. Call enable_postgis(engine) first."""
    Base.metadata.create_all(engine)
