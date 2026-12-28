"""ArcGIS geometry conversion (unit) + a live-marked geometry pull (opt-in network)."""

from __future__ import annotations

import httpx
import pytest

from mecklenburg_housing.ingest import arcgis_client, cama_client
from mecklenburg_housing.ingest.arcgis_client import (
    ArcGisParcelClient,
    arcgis_rings_to_wkt,
)

_FIELD_MAP = {"PID": "parcel_id", "NC_PIN": "nc_pin", "OBJECTID": "object_id"}


def test_rings_to_wkt_simple_square() -> None:
    # ArcGIS outer rings are clockwise; a unit square closed ring.
    geom = {"rings": [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]]}
    wkt = arcgis_rings_to_wkt(geom)
    assert wkt.startswith("POLYGON")


def test_rings_to_wkt_empty() -> None:
    assert arcgis_rings_to_wkt(None) == ""
    assert arcgis_rings_to_wkt({}) == ""
    assert arcgis_rings_to_wkt({"rings": []}) == ""


def test_pagination_stops_on_short_page() -> None:
    # Two features, page_size 3, no exceededTransferLimit -> single page, no second fetch.
    page = {
        "features": [
            {
                "attributes": {"PID": "03120630", "NC_PIN": "x", "OBJECTID": 1},
                "geometry": {"rings": [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]]},
            },
            {
                "attributes": {"PID": "16508192", "NC_PIN": "y", "OBJECTID": 2},
                "geometry": {"rings": [[[0, 0], [0, 2], [2, 2], [2, 0], [0, 0]]]},
            },
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=page)

    transport = httpx.MockTransport(handler)
    client = ArcGisParcelClient(
        "http://test/query",
        _FIELD_MAP,
        page_size=3,
        request_delay_seconds=0,
        client=httpx.Client(transport=transport),
    )
    parcels = list(client.iter_parcels())
    assert [p.parcel_id for p in parcels] == ["03120630", "16508192"]
    assert parcels[0].geom_wkt.startswith("POLYGON")


def test_user_agents_are_honest_not_spoofed() -> None:
    """Legal review H4: the UA identifies the project + a contact, never masquerades as a browser.

    The confirmed POLARIS host is not Cloudflare-gated, so an honest UA is correct. We assert the
    UA carries the project name and a contact, and does NOT pretend to be Chrome/Mozilla.
    """
    for ua in (arcgis_client._DEFAULT_UA, cama_client._DEFAULT_UA):
        assert "mecklenburg-housing-analyzer" in ua
        assert "contact" in ua.lower()
        assert "Mozilla" not in ua
        assert "Chrome" not in ua


def test_geometry_exception_degrades_to_null_not_abort(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """BUG #1: a shapely TopologyException on ONE parcel must not abort the whole pull.

    The bad parcel (mirroring real PIDs '07310141' / '15301231') degrades to empty WKT (loaded as
    NULL geom), and the rest of the page still yields. We simulate the exception by making the
    ring->WKT conversion raise for the offending parcel's geometry only.
    """
    good_ring = [[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]
    bad_ring = [[9, 9], [9, 8], [8, 8], [8, 9], [9, 9]]  # marker geometry that will "explode"
    page = {
        "features": [
            {"attributes": {"PID": "07310141", "NC_PIN": "x", "OBJECTID": 1},
             "geometry": {"rings": [bad_ring]}},
            {"attributes": {"PID": "03120630", "NC_PIN": "y", "OBJECTID": 2},
             "geometry": {"rings": [good_ring]}},
        ]
    }

    real = arcgis_client.arcgis_rings_to_wkt

    def flaky(geometry):  # type: ignore[no-untyped-def]
        # shapely surfaces a GEOS TopologyException as GEOSException; use the real message.
        from shapely.errors import GEOSException

        if geometry and geometry.get("rings") == [bad_ring]:
            raise GEOSException(
                "TopologyException: unable to assign free hole to a shell"
            )
        return real(geometry)

    monkeypatch.setattr(arcgis_client, "arcgis_rings_to_wkt", flaky)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=page)

    client = ArcGisParcelClient(
        "http://test/query",
        _FIELD_MAP,
        page_size=3,
        request_delay_seconds=0,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    parcels = list(client.iter_parcels())
    # BOTH parcels survive; the bad one has empty WKT (-> NULL geom in the loader), not an abort.
    by_pid = {p.parcel_id: p for p in parcels}
    assert set(by_pid) == {"07310141", "03120630"}
    assert by_pid["07310141"].geom_wkt == ""  # degraded to NULL geometry
    assert by_pid["03120630"].geom_wkt.startswith("POLYGON")  # untouched parcel is fine


@pytest.mark.live
def test_live_polaris_first_page() -> None:
    """Opt-in: hits the real POLARIS service. Run with `pytest -m live`."""
    url = (
        "https://gis.charlottenc.gov/arcgis/rest/services/CountyData/Parcels/"
        "MapServer/0/query"
    )
    client = ArcGisParcelClient(url, _FIELD_MAP, page_size=5, request_delay_seconds=0)
    first = next(iter(client.iter_parcels()))
    assert first.parcel_id
    assert first.geom_wkt.startswith(("POLYGON", "MULTIPOLYGON"))


# --- ring orientation: ArcGIS outer rings are clockwise, holes counter-clockwise ---------------


def _square(x: float, y: float, size: float, *, clockwise: bool) -> list[list[float]]:
    ring = [[x, y], [x, y + size], [x + size, y + size], [x + size, y], [x, y]]
    return ring if clockwise else ring[::-1]


@pytest.mark.parametrize("hole_at", [1, 4])  # off-center, then centered (used to be invalid)
def test_hole_is_cut_out_of_parcel(hole_at: float) -> None:
    from shapely import wkt

    rings = [_square(0, 0, 10, clockwise=True), _square(hole_at, hole_at, 2, clockwise=False)]
    geom = wkt.loads(arcgis_rings_to_wkt({"rings": rings}))
    assert geom.is_valid
    assert geom.area == 96  # 10x10 parcel minus a 2x2 hole


def test_two_part_parcel_keeps_both_parts() -> None:
    from shapely import wkt

    rings = [_square(0, 0, 2, clockwise=True), _square(5, 5, 2, clockwise=True)]
    geom = wkt.loads(arcgis_rings_to_wkt({"rings": rings}))
    assert geom.geom_type == "MultiPolygon"
    assert geom.area == 8


def test_island_inside_hole_keeps_its_own_hole() -> None:
    from shapely import wkt

    rings = [
        _square(0, 0, 20, clockwise=True),
        _square(2, 2, 16, clockwise=False),
        _square(5, 5, 10, clockwise=True),
        _square(8, 8, 2, clockwise=False),
    ]
    geom = wkt.loads(arcgis_rings_to_wkt({"rings": rings}))
    assert geom.is_valid
    assert geom.area == (400 - 256) + (100 - 4)
