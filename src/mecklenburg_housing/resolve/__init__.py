"""Owner identity resolution + source reconciliation (handoff §3, §5).

- normalize: owner-string -> normalized name + mailing fingerprint.
- classify:  owner-string -> INDIVIDUAL vs ENTITY.
- reconcile: join POLARIS/CAMA parcels to deeds on PID + book/page (fuzzy for old records).

All of this is BATCH. It never runs per-request (handoff §5) — the API serves the
precomputed output of these stages.
"""
