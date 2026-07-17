"""FastAPI backend. Serves PRECOMPUTED aggregates from derived tables (handoff §5).

Hard rule: this layer NEVER runs entity resolution or analytics on request — it reads what
the batch jobs already computed. It also enforces the PII posture (handoff §6): owner names
masked by default, aggregate-first, no unauthenticated bulk owner list.
"""
