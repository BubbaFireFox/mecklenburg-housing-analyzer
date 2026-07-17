"""Mecklenburg County housing trends + owner-pattern analyzer.

Ingests POLARIS parcel geometry + a pluggable CAMA attribute source + Register of Deeds
history, resolves owner identity, and serves PRECOMPUTED aggregates (multi-home tiers,
frequent movers, purchasing trends). Public-record data; mask-by-default posture (handoff §6).
"""

__version__ = "0.1.0"
