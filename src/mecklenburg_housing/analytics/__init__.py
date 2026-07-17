"""Analytics batch (handoff §4). Runs after each ingest, writes DERIVED tables.

- trends:          price/sqft over time, sales volume & velocity, accumulation flow.
- multi_home:      tiered multi-property owner flag (2 / 3-5 / 6+).
- frequent_movers: median-hold-time mover flag, sourced from reconciled deed chains.

Everything here is precomputed into derived tables (db/models.py). The FastAPI backend
reads those tables; it NEVER runs this code per request (handoff §5).
"""
