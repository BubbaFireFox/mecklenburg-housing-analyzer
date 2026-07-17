"""BUG #4 regression: real situs strings carry no ZIP, so trends need a MasterAddress situs ZIP.

Covers the whole shape of the fix without a live Postgres:
  1. the tail-of-string parser returns None for the REAL "... NC" situs strings (the root cause),
  2. enrich_situs_zip stamps a real situs ZIP onto CamaRows from a PID -> ZIP map, and
  3. once rows carry that situs ZIP, trend buckets actually populate (the observed failure was
     zero buckets because every situs_zip was NULL).
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from mecklenburg_housing.analytics.trends import sales_volume_velocity
from mecklenburg_housing.batch import _situs_zip
from mecklenburg_housing.config import AppConfig
from mecklenburg_housing.ingest.master_address_client import enrich_situs_zip
from mecklenburg_housing.types import CamaRow


def _row(pid: str, situs: str, situs_zip: str | None = None) -> CamaRow:
    return CamaRow(
        parcel_id=pid,
        owner_name="SMITH JOHN",
        owner2_last=None,
        owner2_first=None,
        owner_mail_street="1 MAIN ST",
        owner_mail_street2=None,
        owner_mail_city="CHARLOTTE",
        owner_mail_state="NC",
        owner_mail_zip="28202",
        situs_address=situs,
        situs_zip=situs_zip,
        land_use_code="SINGLE FAMILY RESIDENTIAL",
        sale_date=date(2026, 3, 1),
        sale_price=300000.0,
        deed_book=None,
        deed_page=None,
        assessed_value=300000.0,
        heated_sqft=None,
        year_built=None,
    )


def test_real_situs_string_has_no_parseable_zip() -> None:
    # The EXACT real shape from the live run: ends in "NC" with no ZIP -> parser returns None.
    assert _situs_zip("914 LOUISE AV CHARLOTTE NC") is None
    assert _situs_zip("EARING JAKE 804 GREENLEAF AVE CHARLOTTE NC") is None
    # A row that DOES carry a trailing ZIP still parses (the fallback path stays correct).
    assert _situs_zip("123 MAIN ST CHARLOTTE NC 28202") == "28202"


def test_enrich_situs_zip_stamps_from_master_address_map() -> None:
    pid_zip = {"07310141": "28202", "15301231": "28203"}
    rows = [
        _row("07310141", "914 LOUISE AV CHARLOTTE NC"),
        _row("15301231", "77 SOUTH BLVD CHARLOTTE NC"),
        _row("99999999", "5 UNMATCHED RD CHARLOTTE NC"),  # no MasterAddress match -> stays None
    ]
    out = {r.parcel_id: r.situs_zip for r in enrich_situs_zip(rows, pid_zip)}
    assert out["07310141"] == "28202"
    assert out["15301231"] == "28203"
    assert out["99999999"] is None  # unmatched rows keep NULL (never the mailing ZIP)


def test_enrich_does_not_overwrite_existing_situs_zip() -> None:
    rows = [_row("07310141", "914 LOUISE AV CHARLOTTE NC", situs_zip="28299")]
    out = list(enrich_situs_zip(rows, {"07310141": "28202"}))
    assert out[0].situs_zip == "28299"  # a pre-set situs ZIP wins


def test_trend_buckets_populate_from_enriched_situs_zip(config: AppConfig) -> None:
    """The core failure: buckets were empty because situs_zip was NULL for every row.

    After enrichment, feeding the situs ZIP as the trend `area` produces non-empty buckets.
    """
    pid_zip = {f"p{i}": "28202" for i in range(8)}
    rows = [_row(f"p{i}", f"{i} LOUISE AV CHARLOTTE NC") for i in range(8)]
    enriched = list(enrich_situs_zip(rows, pid_zip))
    # Mirror what batch.compute_analytics does: situs_zip becomes the trend `area`.
    sales = pd.DataFrame(
        {
            "area": [r.situs_zip for r in enriched],
            "sale_date": pd.to_datetime([r.sale_date for r in enriched]),
        }
    )
    out = sales_volume_velocity(sales, config.trends)
    volume = out[out["metric"] == "sales_volume"]
    assert not volume.empty, "trend buckets must populate from a real situs ZIP"
    assert set(volume["area"]) == {"28202"}
    assert int(volume["value"].iloc[0]) == 8
