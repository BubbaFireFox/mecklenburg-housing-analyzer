"""CAMA client field mapping + epoch-date parsing against a mocked ArcGIS response."""

from __future__ import annotations

from datetime import date

import httpx

from mecklenburg_housing.ingest.cama_client import CamaClient

# Mirrors the resolved config/attribute_field_map.yaml cama_attributes block.
_CFG = {
    "source_type": "arcgis",
    "service_url": "http://test/query",
    "page_size": 2000,
    "fields": {
        "pid": "parcel_id",
        "full_owner_name": "owner_name",
        "txt_mailaddr1": "owner_mail_street",
        "txt_city": "owner_mail_city",
        "txt_state": "owner_mail_state",
        "txt_zipcode": "owner_mail_zip",
        "situsaddress1": "situs_address",
        "txt_propertyuse_desc": "land_use_code",
        "dte_dateofsale": "sale_date",
        "amt_price": "sale_price",
        "amt_totalvalue": "assessed_value",
    },
}


def _client(page: dict[str, object]) -> CamaClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=page)

    return CamaClient(
        _CFG,
        request_delay_seconds=0,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_maps_fields_and_parses_epoch_date() -> None:
    # 2023-02-21 UTC in epoch millis.
    page = {
        "features": [
            {
                "attributes": {
                    "pid": "16508192",
                    "full_owner_name": "MU JOSHUA",
                    "txt_mailaddr1": "1118 SHADOWBROOK LN",
                    "txt_city": "CHARLOTTE",
                    "txt_state": "NC",
                    "txt_zipcode": "28211",
                    "situsaddress1": "7617 EAST LANE DR CHARLOTTE NC",
                    "txt_propertyuse_desc": "SINGLE FAMILY RESIDENTIAL",
                    "dte_dateofsale": 1676937600000,
                    "amt_price": None,
                    "amt_totalvalue": 428100.0,
                }
            }
        ]
    }
    rows = list(_client(page).iter_rows())
    assert len(rows) == 1
    r = rows[0]
    assert r.parcel_id == "16508192"
    assert r.owner_name == "MU JOSHUA"
    assert r.land_use_code == "SINGLE FAMILY RESIDENTIAL"
    assert r.sale_date == date(2023, 2, 21)
    assert r.sale_price is None
    assert r.assessed_value == 428100.0
    # Documented gap: no sqft / year built in this source.
    assert r.heated_sqft is None
    assert r.year_built is None


def test_arcgis_error_body_raises() -> None:
    client = _client({"error": {"code": 400, "message": "bad"}})
    try:
        list(client.iter_rows())
    except httpx.HTTPError as exc:
        assert "ArcGIS error" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected HTTPError on ArcGIS error body")


def test_delta_repulls_every_unit_of_a_recently_sold_parcel() -> None:
    # One condo PID, two units. Only unit A sold recently, but both rows must come back.
    unit_a = {"attributes": {"pid": "07321C99", "full_owner_name": "UNIT A"}}
    unit_b = {"attributes": {"pid": "07321C99", "full_owner_name": "UNIT B"}}
    wheres: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        where = request.url.params["where"]
        wheres.append(where)
        features = [unit_a] if "dte_dateofsale" in where else [unit_a, unit_b]
        return httpx.Response(200, json={"features": features})

    client = CamaClient(
        _CFG,
        request_delay_seconds=0,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    rows = list(client.iter_delta(date(2026, 6, 1)))

    assert [r.owner_name for r in rows] == ["UNIT A", "UNIT B"]
    # DATE literal: the live service answers a raw epoch number with an error.
    assert wheres == ["dte_dateofsale >= DATE '2026-06-01'", "pid IN ('07321C99')"]
