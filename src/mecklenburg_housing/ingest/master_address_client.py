"""MasterAddress situs-ZIP client (BUG #4).

WHY THIS EXISTS. Trends group by PROPERTY area (the parcel's physical ZIP), but the CAMA
ownership view carries no situs ZIP: its situs string ends "... CHARLOTTE NC" with NO trailing
ZIP (e.g. "914 LOUISE AV CHARLOTTE NC"), so a tail-of-string parse yields NULL for every row and
zero trend buckets ever form. The owner's MAILING ZIP is the wrong key — an out-of-county landlord
would bucket their Charlotte parcels under their home ZIP.

The correct situs ZIP lives on the county MasterAddress service (confirmed in field_map.yaml):
  https://gis.charlottenc.gov/arcgis/rest/services/CountyData/MasterAddress/MapServer/0/query
which carries `ZipCode` plus parcel ids (`TaxParcelID` / `ParcelID`) that join to the CAMA/POLARIS
PID. This client pulls (PID -> situs ZIP) pairs so ingest can stamp each CAMA row with a real
property ZIP.

Same honest-UA / throttling posture as the other ArcGIS clients (legal review H4/§9).
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Iterator
from dataclasses import replace
from typing import Any

import httpx
import structlog

from mecklenburg_housing.types import CamaRow

log = structlog.get_logger(__name__)

_DEFAULT_UA = (
    "mecklenburg-housing-analyzer/0.1 (+https://example.org/mecklenburg-housing-analyzer; "
    "contact: takedown@example.org)"
)


class MasterAddressClient:
    """Pulls (PID, situs ZIP) pairs from the MasterAddress service, paginated like POLARIS.

    Field mapping (real -> logical) comes from the ``master_address`` block of
    config/field_map.yaml. We only need the join key (``parcel_id``) and ``situs_zip``, so we
    request just those out-fields. ``iter_pid_zip`` yields one (pid, zip) pair per address row;
    ``build_pid_zip_map`` collapses them to one ZIP per PID.
    """

    def __init__(
        self,
        field_map: dict[str, Any],
        *,
        page_size: int = 2000,
        request_delay_seconds: float = 0.5,
        client: httpx.Client | None = None,
    ) -> None:
        self._cfg = field_map  # the master_address block
        self._fields: dict[str, str] = field_map.get("fields", {})  # real -> logical
        self._url: str = field_map.get("service_url", "")
        self._page_size = page_size
        self._delay = request_delay_seconds
        self._client = client or httpx.Client(
            timeout=90.0, headers={"User-Agent": _DEFAULT_UA}
        )

    def _join_real_field(self) -> str | None:
        """Real column that maps to the logical join key (parcel_id).

        The service exposes several parcel-id variants (TaxParcelID / GISParcelID / ParcelID); the
        field map picks the one confirmed to match PID. We prefer the field mapped to `parcel_id`.
        """
        for real, logical in self._fields.items():
            if logical == "parcel_id":
                return real
        return None

    def _zip_real_field(self) -> str | None:
        for real, logical in self._fields.items():
            if logical == "situs_zip":
                return real
        return None

    def iter_pid_zip(self) -> Iterator[tuple[str, str]]:
        """Yield (pid, situs_zip) for every MasterAddress row that has both."""
        pid_field = self._join_real_field()
        zip_field = self._zip_real_field()
        if not pid_field or not zip_field:
            raise ValueError(
                "master_address field map must map a parcel_id join field and a situs_zip field"
            )
        out_fields = f"{pid_field},{zip_field}"
        offset = 0
        while True:
            page = self._fetch_page(out_fields=out_fields, offset=offset)
            features: list[dict[str, Any]] = page.get("features", [])
            if not features:
                return
            for feat in features:
                attrs = feat.get("attributes", {})
                pid = attrs.get(pid_field)
                zip_ = attrs.get(zip_field)
                if pid is None or zip_ is None:
                    continue
                pid_s = str(pid).strip()
                zip_s = _base_zip(str(zip_))
                if pid_s and zip_s:
                    yield pid_s, zip_s
            if not page.get("exceededTransferLimit") and len(features) < self._page_size:
                return
            offset += self._page_size
            if self._delay > 0:
                time.sleep(self._delay)

    def build_pid_zip_map(self) -> dict[str, str]:
        """Collapse the address rows to one situs ZIP per PID (first non-empty wins).

        A PID can carry several address points (e.g. a multi-unit parcel); they share a ZIP in
        practice, so keeping the first is correct and deterministic.
        """
        mapping: dict[str, str] = {}
        for pid, zip_ in self.iter_pid_zip():
            mapping.setdefault(pid, zip_)
        log.info("master_address.pid_zip_built", pids=len(mapping))
        return mapping

    def _fetch_page(self, *, out_fields: str, offset: int) -> dict[str, Any]:
        params = {
            "where": "1=1",
            "outFields": out_fields,
            "returnGeometry": "false",
            "f": "json",
            "resultOffset": str(offset),
            "resultRecordCount": str(self._page_size),
        }
        log.info("master_address.fetch_page", offset=offset, page_size=self._page_size)
        resp = self._client.get(self._url, params=params)
        resp.raise_for_status()
        data: dict[str, Any] = resp.json()
        if "error" in data:  # ArcGIS returns HTTP 200 with an error body on bad queries
            raise httpx.HTTPError(f"ArcGIS error: {data['error']}")
        return data


def enrich_situs_zip(
    rows: Iterable[CamaRow], pid_zip: dict[str, str]
) -> Iterator[CamaRow]:
    """Stamp each CamaRow's situs_zip from the MasterAddress (PID -> situs ZIP) map (BUG #4).

    Only fills situs_zip when the row doesn't already carry one and the PID has a match. Rows with
    no match keep situs_zip=None (trends simply skip them — they carry no property area). This is
    the ONLY situs-ZIP source; we deliberately do NOT fall back to the owner's MAILING ZIP, which
    is a different place (an out-of-county owner would mis-bucket their parcels).
    """
    for r in rows:
        if r.situs_zip:
            yield r
            continue
        z = pid_zip.get(r.parcel_id.strip()) if r.parcel_id else None
        yield replace(r, situs_zip=z) if z else r


def _base_zip(zip_: str) -> str:
    """5-digit base ZIP (drops ZIP+4 and any non-digits). '' if none."""
    digits = "".join(c for c in zip_ if c.isdigit())
    return digits[:5]
