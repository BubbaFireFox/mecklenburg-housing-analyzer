"""Ingest clients. One module per source; each is independently runnable and pluggable.

- arcgis_client:  POLARIS parcel GEOMETRY (confirmed live).
- cama_client:    pluggable CAMA attribute source (owner/address/sale/sqft) — SCOUT PENDING.
- deeds_ingest:   Register of Deeds bulk export read from deeds_raw/ (local file drop).
"""
