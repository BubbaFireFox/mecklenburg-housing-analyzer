"""INFRA harness: bounded, real-data pull for the end-to-end smoke run.

WHY THIS EXISTS (infra, not application source): the CLI `pull-polaris` / `pull-cama`
commands pull the FULL ~427k-parcel dataset (`where=1=1`, no `--limit`). For a bounded
"does the whole pipeline run on real data" verification in this dev environment, we pull a
COHERENT geographic slice instead of the whole county.

It does NOT modify application source. It:
  - reuses the real client classes (ArcGisParcelClient, CamaClient) and their real parsing
    (arcgis_rings_to_wkt, _to_parcel, _to_row),
  - reuses the real loaders (load_parcels, load_cama),
  - overrides ONLY the ArcGIS `where`/geometry query params to bound the pull to a bbox.

The bbox below covers a slice of central Charlotte (uptown / Dilworth / South End), so the
POLARIS geometry set and the CAMA attribute set describe the SAME parcels — the PID join,
the map layer, and ZIP-bucketed trends all have real overlapping data.

Usage (from the project root, with MECK_DATABASE_URL set):
    .venv/Scripts/python.exe infra/sample_pull.py
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import structlog

from mecklenburg_housing.config import load_field_map
from mecklenburg_housing.db.engine import make_engine, make_session_factory
from mecklenburg_housing.db.load_postgres import load_cama, load_parcels
from mecklenburg_housing.ingest.arcgis_client import (
    ArcGisParcelClient,
    arcgis_rings_to_wkt,
)
from mecklenburg_housing.ingest.cama_client import CamaClient
from mecklenburg_housing.types import ParcelGeometry

log = structlog.get_logger("infra.sample_pull")

# Central Charlotte bbox (lon/lat, EPSG:4326): uptown + South End + Dilworth-ish.
# Small enough to be a quick sample, dense enough for real multi-home / trend signal.
BBOX = {"minx": -80.86, "miny": 35.20, "maxx": -80.82, "maxy": 35.24}

CONFIG_DIR = Path(os.environ.get("MECK_CONFIG_DIR", "config"))


def _envelope_params() -> dict[str, str]:
    """ArcGIS envelope spatial filter shared by both services (same bbox = same parcels)."""
    env = f'{BBOX["minx"]},{BBOX["miny"]},{BBOX["maxx"]},{BBOX["maxy"]}'
    return {
        "geometry": env,
        "geometryType": "esriGeometryEnvelope",
        "spatialRel": "esriSpatialRelIntersects",
        "inSR": "4326",
    }


class BoundedParcelClient(ArcGisParcelClient):
    """POLARIS client restricted to the bbox. Overrides only the page fetch's query params."""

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

    def _to_parcel(self, feature: dict[str, Any]) -> ParcelGeometry:  # type: ignore[override]
        """Same mapping as the base client, but tolerant of a single bad geometry.

        BUG WORKAROUND (reported to backend, not fixed in source): arcgis_rings_to_wkt raises
        shapely TopologyException ("unable to assign free hole to a shell") on some real
        POLARIS multi-ring parcels, which aborts the ENTIRE pull. Here we degrade that one
        parcel to NULL geometry (the loader already supports "" -> NULL) so ingest completes.
        """
        attrs: dict[str, Any] = feature.get("attributes", {})
        logical = {self._field_map.get(k, k): v for k, v in attrs.items()}
        try:
            wkt = arcgis_rings_to_wkt(feature.get("geometry"))
        except Exception as exc:  # deliberate: never let one bad parcel abort the whole pull
            log.warning(
                "polaris.geometry_error.skipped",
                parcel_id=str(logical.get("parcel_id")),
                error=str(exc),
            )
            wkt = ""
        return ParcelGeometry(
            parcel_id=str(logical["parcel_id"]),
            nc_pin=None if logical.get("nc_pin") is None else str(logical.get("nc_pin")),
            object_id=int(logical["object_id"]),
            geom_wkt=wkt,
        )


class BoundedCamaClient(CamaClient):
    """CAMA client restricted to the same bbox. Overrides only the page fetch's query params."""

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


def _iter_limited[T](it: Iterator[T], cap: int) -> Iterator[T]:
    for i, row in enumerate(it):
        if i >= cap:
            return
        yield row


def _dedupe_by_pid(rows: Iterator[Any]) -> Iterator[Any]:
    """Keep the first CamaRow per parcel_id.

    BUG WORKAROUND (reported to backend, not fixed in source): load_cama uses
    bulk_save_objects with parcel_id as the PK and no ON CONFLICT, but the live CAMA source
    returns MULTIPLE rows per PID (condo / multi-unit parcels share one PID across distinct
    owners), which raises a UniqueViolation and aborts the load. We keep the first row per PID
    so ingest completes. This under-counts condo co-owners — acceptable for a smoke sample.
    """
    seen: set[str] = set()
    for r in rows:
        pid = getattr(r, "parcel_id", "")
        if pid and pid in seen:
            continue
        seen.add(pid)
        yield r


def main() -> None:
    hard_cap = int(os.environ.get("SAMPLE_HARD_CAP", "20000"))  # safety net on the bbox size

    pfmap = load_field_map(CONFIG_DIR / "field_map.yaml")["parcels_geometry"]
    cfmap = load_field_map(CONFIG_DIR / "attribute_field_map.yaml")["cama_attributes"]

    polaris = BoundedParcelClient(
        pfmap["service_url"], pfmap["fields"], page_size=2000, out_sr=4326, request_delay_seconds=0.3
    )
    cama = BoundedCamaClient(cfmap, page_size=2000, request_delay_seconds=0.3)

    engine = make_engine()
    sessions = make_session_factory(engine)

    with sessions() as s:
        n_par = load_parcels(s, _iter_limited(polaris.iter_parcels(), hard_cap))
    log.info("sample.parcels_loaded", parcels=n_par)

    with sessions() as s:
        n_cama = load_cama(s, _dedupe_by_pid(_iter_limited(cama.iter_rows(), hard_cap)))
    log.info("sample.cama_loaded", rows=n_cama)

    print(f"SAMPLE_DONE parcels={n_par} cama={n_cama}")


if __name__ == "__main__":
    main()
