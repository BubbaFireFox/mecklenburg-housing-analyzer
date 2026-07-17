"""Storage layer: Postgres + PostGIS via SQLAlchemy.

Two table families (handoff §5):
  - STAGING: raw pulls (parcels geometry, CAMA attributes, deed records) — source of truth,
    replaceable on each ingest.
  - DERIVED: resolved owners + precomputed analytics (multi-home, movers, trends) that the
    API serves. Recomputed after every nightly ingest; the API never recomputes on request.
"""
