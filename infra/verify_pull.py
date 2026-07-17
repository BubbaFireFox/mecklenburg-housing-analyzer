"""INFRA harness: bounded, real-data pull that EXERCISES THE SOURCE bug fixes.

WHY A SECOND HARNESS (vs infra/sample_pull.py). sample_pull.py predated the source fixes and
carried its OWN workarounds for BUG #1 (per-parcel geometry tolerance) and BUG #3 (dedupe by
PID). Running that harness would MASK whether the fixes actually landed in src/, because the
harness would paper over a still-broken source.

This harness deliberately does the opposite:
  - It uses the REAL, UNMODIFIED source client methods: ArcGisParcelClient._to_parcel (BUG #1
    geometry tolerance must come from SOURCE) and CamaClient._to_row.
  - It uses the REAL loaders load_parcels / load_cama with NO dedupe (BUG #3 must be handled by
    the surrogate-PK schema in SOURCE, not by the harness).
  - It overrides ONLY the ArcGIS `where`/geometry query params to bound BOTH services (POLARIS +
    CAMA) to ONE shared bbox, so the PID join, map layer, and ZIP trends have overlapping data.

If a bug fix regressed, THIS harness will crash exactly where the unbounded CLI would — that is
the point. It does not modify application source.

The MasterAddress situs-ZIP enrichment (BUG #4) is applied here too, bounded to the same bbox,
using the real MasterAddressClient + enrich_situs_zip, so trends can form real ZIP buckets.

Usage (from the project root; MECK_DATABASE_URL auto-loads from .env):
    .venv/Scripts/python.exe infra/verify_pull.py
Env:
    VERIFY_BBOX   "minx,miny,maxx,maxy" (lon/lat 4326). Default: large central-Charlotte box.
    VERIFY_HARD_CAP  safety net on rows per service (default 200000).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import structlog

from mecklenburg_housing.config import load_env_file, load_field_map
from mecklenburg_housing.db.engine import make_engine, make_session_factory
from mecklenburg_housing.db.load_postgres import load_cama, load_parcels
from mecklenburg_housing.ingest.arcgis_client import ArcGisParcelClient
from mecklenburg_housing.ingest.cama_client import CamaClient
from mecklenburg_housing.ingest.master_address_client import (
    MasterAddressClient,
    enrich_situs_zip,
)

load_env_file()
log = structlog.get_logger("infra.verify_pull")

# Default: a LARGE central/near-Charlotte box (bigger than sample_pull's -80.86..-80.82 /
# 35.20..35.24). Covers uptown, South End, Dilworth, Plaza-Midwood, NoDa, Elizabeth, and out
# toward SouthPark/east — a dense residential + condo swath, so condo dup-PID (BUG #3) and
# multi-ring geometry (BUG #1) both get exercised at scale.
_DEFAULT_BBOX = "-80.90,35.15,-80.72,35.28"


def _bbox() -> dict[str, float]:
    raw = os.environ.get("VERIFY_BBOX", _DEFAULT_BBOX)
    minx, miny, maxx, maxy = (float(x) for x in raw.split(","))
    return {"minx": minx, "miny": miny, "maxx": maxx, "maxy": maxy}


BBOX = _bbox()


def _envelope_params() -> dict[str, str]:
    env = f'{BBOX["minx"]},{BBOX["miny"]},{BBOX["maxx"]},{BBOX["maxy"]}'
    return {
        "geometry": env,
        "geometryType": "esriGeometryEnvelope",
        "spatialRel": "esriSpatialRelIntersects",
        "inSR": "4326",
    }


class BoundedParcelClient(ArcGisParcelClient):
    """POLARIS client bounded to the bbox. Overrides ONLY the page-fetch query params.

    Critically, it does NOT override _to_parcel: BUG #1 geometry tolerance must be exercised
    from the real source method. If the source fix regressed, iter_parcels() will raise here.
    """

    def _fetch_page(self, offset: int) -> dict[str, Any]:  # type: ignore[override]
        params = {
            "where": "1=1",
            "outFields": "*",
            "f": "json",
            "returnGeometry": "true",
            "outSR": str(self._out_sr),
            "resultOffset": str(offset),
            "resultRecordCount": str(self._page_size),
            **_envelope_params(),
        }
        log.info("polaris.bounded.fetch_page", offset=offset)
        resp = self._client.get(self._url, params=params)
        resp.raise_for_status()
        return resp.json()  # type: ignore[no-any-return]


class BoundedCamaClient(CamaClient):
    """CAMA client bounded to the SAME bbox. Overrides ONLY the page-fetch query params.

    Does NOT override _to_row and adds NO dedupe: BUG #3 (multiple owners per condo PID) must be
    absorbed by the surrogate-PK schema + real load_cama. If that regressed, load_cama raises a
    UniqueViolation here.
    """

    def _fetch_page(self, *, where: str, out_fields: str, offset: int) -> dict[str, Any]:  # type: ignore[override]
        import httpx

        params = {
            "where": where,
            "outFields": out_fields,
            "returnGeometry": "false",
            "f": "json",
            "resultOffset": str(offset),
            "resultRecordCount": str(self._page_size),
            **_envelope_params(),
        }
        log.info("cama.bounded.fetch_page", offset=offset)
        resp = self._client.get(self._url, params=params)
        resp.raise_for_status()
        data: dict[str, Any] = resp.json()
        if "error" in data:
            raise httpx.HTTPError(f"ArcGIS error: {data['error']}")
        return data


class BoundedMasterAddressClient(MasterAddressClient):
    """MasterAddress client bounded to the SAME bbox (situs-ZIP enrichment for BUG #4)."""

    def _fetch_page(self, *, out_fields: str, offset: int) -> dict[str, Any]:  # type: ignore[override]
        import httpx

        params = {
            "where": "1=1",
            "outFields": out_fields,
            "returnGeometry": "false",
            "f": "json",
            "resultOffset": str(offset),
            "resultRecordCount": str(self._page_size),
            **_envelope_params(),
        }
        log.info("master_address.bounded.fetch_page", offset=offset)
        resp = self._client.get(self._url, params=params)
        resp.raise_for_status()
        data: dict[str, Any] = resp.json()
        if "error" in data:
            raise httpx.HTTPError(f"ArcGIS error: {data['error']}")
        return data


def _iter_limited[T](it: Iterator[T], cap: int) -> Iterator[T]:
    for i, row in enumerate(it):
        if i >= cap:
            log.warning("verify.hard_cap_hit", cap=cap)
            return
        yield row


def main() -> None:
    config_dir = Path(os.environ.get("MECK_CONFIG_DIR", "config"))
    hard_cap = int(os.environ.get("VERIFY_HARD_CAP", "200000"))

    pfmap = load_field_map(config_dir / "field_map.yaml")["parcels_geometry"]
    cfmap = load_field_map(config_dir / "attribute_field_map.yaml")["cama_attributes"]
    ammap = load_field_map(config_dir / "field_map.yaml").get("master_address")

    polaris = BoundedParcelClient(
        pfmap["service_url"], pfmap["fields"], page_size=2000, out_sr=4326,
        request_delay_seconds=0.2,
    )
    cama = BoundedCamaClient(cfmap, page_size=2000, request_delay_seconds=0.2)

    engine = make_engine()
    sessions = make_session_factory(engine)

    # --- POLARIS (BUG #1: real _to_parcel, must not abort on multi-ring geometry) ---
    with sessions() as s:
        n_par = load_parcels(s, _iter_limited(polaris.iter_parcels(), hard_cap))
    log.info("verify.parcels_loaded", parcels=n_par)

    # --- CAMA rows, enriched with situs ZIP from MasterAddress (BUG #4) ---
    rows: Iterator[Any] = _iter_limited(cama.iter_rows(), hard_cap)
    if ammap and ammap.get("service_url"):
        try:
            ma = BoundedMasterAddressClient(ammap, request_delay_seconds=0.2)
            pid_zip = ma.build_pid_zip_map()
            log.info("verify.master_address_pids", pids=len(pid_zip))
            rows = enrich_situs_zip(rows, pid_zip)
        except Exception as exc:  # best-effort, never fatal to the pull (mirrors CLI)
            log.warning("verify.situs_zip_enrich_failed", error=str(exc))

    # --- CAMA load (BUG #3: real load_cama, NO dedupe; surrogate PK must absorb dup PIDs) ---
    with sessions() as s:
        n_cama = load_cama(s, rows)
    log.info("verify.cama_loaded", rows=n_cama)

    print(f"VERIFY_DONE parcels={n_par} cama={n_cama} bbox={BBOX}")


if __name__ == "__main__":
    main()
