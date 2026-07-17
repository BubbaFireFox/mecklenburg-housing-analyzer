"""SQLAlchemy engine + session factory. Connection URL comes from MECK_DATABASE_URL (.env)."""

from __future__ import annotations

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from mecklenburg_housing.config import env


def make_engine(url: str | None = None) -> Engine:
    """Create the Postgres engine. Requires the PostGIS extension on the target DB.

    URL defaults to MECK_DATABASE_URL from the environment (see .env.example).
    """
    resolved = url or env("MECK_DATABASE_URL")
    if not resolved:
        raise RuntimeError("MECK_DATABASE_URL is not set (see .env.example)")
    return create_engine(resolved, future=True)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Session factory for batch jobs and API request handlers."""
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)
