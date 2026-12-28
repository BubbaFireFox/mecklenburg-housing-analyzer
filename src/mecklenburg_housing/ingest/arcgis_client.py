"""POLARIS parcel geometry client — ArcGIS REST, paginated.

CONFIRMED live and buildable against:
  https://gis.charlottenc.gov/arcgis/rest/services/CountyData/Parcels/MapServer/0/query
  maxRecordCount=3000, supportsPagination=true (resultOffset/resultRecordCount), outSR=4326.

This layer is GEOMETRY-ONLY. Owner/address/land-use/sale/sqft come from the CAMA source
(cama_client.py), joined on PID. Real field names are locked in config/field_map.yaml.

Legal note (handoff §9): throttle nightly pulls, cache aggressively, respect county ToS.
The `request_delay_seconds` param spaces out paginated requests.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import httpx
import structlog

from mecklenburg_housing.types import ParcelGeometry

log = structlog.get_logger(__name__)

# HONEST, self-identifying User-Agent (legal review H4). We do NOT disguise the client as a
# browser. The confirmed POLARIS host (gis.charlottenc.gov) is not Cloudflare-gated, so an
# honest UA is accepted and is the right thing to do: it lets the county see who is calling and
# contact us if our traffic is a problem. The contact URL is a placeholder — replace it with a
# real project/contact page before a public launch. If a Cloudflare-gated host (e.g.
# maps.mecklenburgcountync.gov) ever blocks this honest UA, that is a SIGNAL to use the
# sanctioned bulk-download path, NOT to spoof a browser — see cama_client.py.
_DEFAULT_UA = (
    "mecklenburg-housing-analyzer/0.1 (+https://example.org/mecklenburg-housing-analyzer; "
    "contact: takedown@example.org)"
)

# Response envelope is ArcGIS JSON: {"features": [{"attributes": {...}, "geometry": {...}}], ...}
# with "exceededTransferLimit": true while more pages remain.


class ArcGisParcelClient:
    """Paginated reader over the POLARIS parcels geometry layer.

    Minimal on purpose: pulls attributes + geometry page by page and yields typed
    ``ParcelGeometry`` records. Field mapping (real -> logical) is applied here from the
    field map; callers pass the loaded ``parcels_geometry`` block of config/field_map.yaml.
    """

    def __init__(
        self,
        query_url: str,
        field_map: dict[str, str],
        *,
        page_size: int = 3000,
        out_sr: int = 4326,
        request_delay_seconds: float = 0.5,
        client: httpx.Client | None = None,
    ) -> None:
        self._url = query_url
        self._field_map = field_map  # real POLARIS field -> logical field
        self._page_size = page_size
        self._out_sr = out_sr
        self._delay = request_delay_seconds
        self._client = client or httpx.Client(
            timeout=60.0, headers={"User-Agent": _DEFAULT_UA}
        )

    def iter_parcels(self) -> Iterator[ParcelGeometry]:
        """Yield every parcel, paging with resultOffset/resultRecordCount until drained."""
        offset = 0
        while True:
            page = self._fetch_page(offset)
            features: list[dict[str, Any]] = page.get("features", [])
            if not features:
                return
            for feat in features:
                yield self._to_parcel(feat)
            if not page.get("exceededTransferLimit") and len(features) < self._page_size:
                return
            offset += self._page_size
            self._throttle()

    def _fetch_page(self, offset: int) -> dict[str, Any]:
        params = {
            "where": "1=1",
            "outFields": "*",
            "f": "json",
            "returnGeometry": "true",
            "outSR": str(self._out_sr),
            "resultOffset": str(offset),
            "resultRecordCount": str(self._page_size),
        }
        log.info("polaris.fetch_page", offset=offset, page_size=self._page_size)
        resp = self._client.get(self._url, params=params)
        resp.raise_for_status()
        return resp.json()  # type: ignore[no-any-return]

    def _to_parcel(self, feature: dict[str, Any]) -> ParcelGeometry:
        """Map one ArcGIS feature to a ParcelGeometry using the field map.

        BUG #1: a single real multi-ring parcel (e.g. PIDs '07310141', '15301231') can make
        shapely raise TopologyException ("unable to assign free hole to a shell") from
        arcgis_rings_to_wkt. That exception, uncaught, used to abort the ENTIRE POLARIS pull. We
        catch it per-parcel, log a WARNING, and degrade THAT parcel to NULL geometry (geom_wkt=""),
        which the loader stores as NULL geom — the attribute join and every other parcel survive.
        One bad boundary must never kill the pull.
        """
        attrs: dict[str, Any] = feature.get("attributes", {})
        logical = {self._field_map.get(k, k): v for k, v in attrs.items()}
        try:
            geom_wkt = arcgis_rings_to_wkt(feature.get("geometry"))
        except Exception as exc:  # deliberate: never let one bad parcel abort the whole pull
            log.warning(
                "polaris.geometry_error.skipped",
                parcel_id=str(logical.get("parcel_id")),
                error=str(exc),
            )
            geom_wkt = ""  # loader converts "" -> NULL geom
        return ParcelGeometry(
            parcel_id=str(logical["parcel_id"]),
            nc_pin=_opt_str(logical.get("nc_pin")),
            object_id=int(logical["object_id"]),
            geom_wkt=geom_wkt,
        )

    def _throttle(self) -> None:
        """Space out paginated requests (handoff §9). Zero delay skips the sleep for tests."""
        if self._delay > 0:
            time.sleep(self._delay)


def _opt_str(v: Any) -> str | None:
    return None if v is None else str(v)


def arcgis_rings_to_wkt(geometry: dict[str, Any] | None) -> str:
    """Convert an ArcGIS esriGeometryPolygon (`rings`) to WKT (assumed SRID 4326).

    ArcGIS encodes polygons as a flat list of rings; by the ArcGIS convention an outer ring is
    clockwise and holes are counter-clockwise. shapely's ``polygonize``-free path here uses the
    orientation to assign holes to their containing shell, producing a Polygon or MultiPolygon.

    Returns "" for empty/absent geometry so a parcel row still loads (some records legitimately
    lack geometry). The caller treats "" as "no geometry".
    """
    if not geometry:
        return ""
    rings = geometry.get("rings")
    if not rings:
        return ""

    # Import shapely lazily: it's a transitive dep via geopandas and only needed at load time,
    # not for importing the module (keeps unit tests that don't touch geometry light).
    from shapely.geometry import MultiPolygon, Polygon
    from shapely.ops import unary_union

    shells: list[list[tuple[float, float]]] = []
    holes: list[list[tuple[float, float]]] = []
    for ring in rings:
        coords = [(float(pt[0]), float(pt[1])) for pt in ring]
        if len(coords) < 4:
            continue
        # Signed area: negative => clockwise (outer ring), positive => CCW (hole).
        if _signed_area(coords) < 0:
            shells.append(coords)
        else:
            holes.append(coords)

    if not shells:
        # No clockwise ring detected (single-ring or unusual orientation) — treat every ring
        # as its own shell so we never silently drop geometry.
        shells = [
            [(float(pt[0]), float(pt[1])) for pt in ring]
            for ring in rings
            if len(ring) >= 4
        ]
        holes = []
    if not shells:
        return ""

    # Give each hole to the SMALLEST shell containing it, so an island inside a hole keeps its own
    # holes instead of the outer shell claiming them too (which would be an invalid polygon).
    shell_polys = [Polygon(s) for s in shells]
    shell_holes: list[list[list[tuple[float, float]]]] = [[] for _ in shells]
    for hole in holes:
        hole_poly = Polygon(hole)
        point = hole_poly.representative_point()
        # The area check skips an island that happens to cover this hole's sample point.
        containing = [
            i
            for i, sp in enumerate(shell_polys)
            if sp.area > hole_poly.area and point.within(sp)
        ]
        if containing:
            owner = min(containing, key=lambda i: shell_polys[i].area)
            shell_holes[owner].append(hole)
    polygons = [
        Polygon(shell, assigned) for shell, assigned in zip(shells, shell_holes, strict=True)
    ]

    geom = polygons[0] if len(polygons) == 1 else unary_union(MultiPolygon(polygons))
    return str(geom.wkt)


def _signed_area(coords: list[tuple[float, float]]) -> float:
    """Twice the shoelace signed area. Negative = clockwise (ArcGIS outer ring)."""
    from itertools import pairwise

    area = 0.0
    for (x1, y1), (x2, y2) in pairwise(coords):
        area += (x1 - x2) * (y2 + y1)
    return area
