"""CAMA attribute-source client.

RESOLVED 2026-07-15 to the Mecklenburg "Tax Parcel Ownership" feature service
(config/attribute_field_map.yaml). This client is a thin, swappable seam: whatever the CAMA
source is, only this module + that YAML change. The rest of the pipeline depends on CamaRow.

PRIMARY path (v1): the BULK feature service on meckgis.mecklenburgcountync.gov, paginated
exactly like POLARIS. It is NOT behind Cloudflare (unlike maps.mecklenburgcountync.gov) and
serves the full ~424k parcels. Joined to POLARIS geometry on PID.

OPTIONAL path: a best-effort nightly REST delta against the live county service is provided
via `iter_delta`, but that host is Cloudflare-gated and may 403/404/520 — it is guarded,
throttled, and treated as best-effort. The bulk pull remains the source of truth.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any

import httpx
import structlog

from mecklenburg_housing.types import CamaRow

log = structlog.get_logger(__name__)

# HONEST, self-identifying User-Agent (legal review H4). We do NOT masquerade as Chrome.
# The PRIMARY bulk host (meckgis.mecklenburgcountync.gov) is NOT Cloudflare-gated and accepts
# an honest UA. The OPTIONAL delta path may touch the Cloudflare-gated county host; if that host
# blocks this honest UA that is a SIGNAL to fall back to the sanctioned bulk-download path (the
# bulk pull is already the source of truth per iter_rows), NOT to disguise the client. Replace
# the placeholder contact URL with a real project/contact page before a public launch.
_DEFAULT_UA = (
    "mecklenburg-housing-analyzer/0.1 (+https://example.org/mecklenburg-housing-analyzer; "
    "contact: takedown@example.org)"
)

# PIDs per `IN (...)` query in iter_delta. Small enough to keep the GET URL under ~2 KB.
_DELTA_PID_CHUNK = 75


class CamaClient:
    """Reads the CAMA attribute source and yields typed ``CamaRow`` records keyed by PID.

    Field mapping (real -> logical) is driven by the ``cama_attributes`` block of
    config/attribute_field_map.yaml. ``source_type`` is "arcgis" for the resolved bulk service.
    """

    def __init__(
        self,
        field_map: dict[str, Any],
        *,
        page_size: int | None = None,
        request_delay_seconds: float = 0.5,
        client: httpx.Client | None = None,
    ) -> None:
        self._cfg = field_map  # the cama_attributes block
        self._fields: dict[str, str] = field_map.get("fields", {})  # real -> logical
        self._url: str = field_map.get("service_url", "")
        self._page_size = page_size or int(field_map.get("page_size", 2000))
        self._delay = request_delay_seconds
        self._client = client or httpx.Client(
            timeout=90.0, headers={"User-Agent": _DEFAULT_UA}
        )

    def iter_rows(self) -> Iterator[CamaRow]:
        """Yield one CamaRow per parcel from the BULK feature service (primary v1 path)."""
        source_type = self._cfg.get("source_type")
        if source_type != "arcgis":
            raise NotImplementedError(
                f"CAMA source_type {source_type!r} not supported. v1 resolved the source to "
                "'arcgis' (meckgis Tax Parcel Ownership). Add a branch here only when a new "
                "source shape (csv_drop / arcgis_hub_download) is actually needed."
            )
        yield from self._iter_arcgis(where="1=1")

    def iter_delta(self, since: date) -> Iterator[CamaRow]:
        """OPTIONAL best-effort delta: ALL rows for every parcel with a sale on/after `since`.

        Two steps, because condos share one PID across many owner rows: find the PIDs with a recent
        sale, then re-pull every row for those PIDs. Yielding only the recently sold units would
        make the loader (which replaces rows per PID) drop their neighbors.

        This is a convenience for incremental refresh, NOT a replacement for the bulk pull: owner
        or value changes without a new sale date are not picked up.
        """
        sale_field = _real_field_for(self._fields, "sale_date")
        if not sale_field:
            raise ValueError("No sale_date field mapped; cannot build a delta query.")
        pid_field = _real_field_for(self._fields, "parcel_id")
        if not pid_field:
            raise ValueError("No parcel_id field mapped; cannot build a delta query.")
        # The service rejects a raw epoch number here (HTTP 200 + error 400); it needs a DATE literal.
        where = f"{sale_field} >= DATE '{since.isoformat()}'"
        pids = sorted({r.parcel_id for r in self._iter_arcgis(where=where) if r.parcel_id})
        log.info("cama.delta_parcels", since=since.isoformat(), parcels=len(pids))
        for start in range(0, len(pids), _DELTA_PID_CHUNK):
            if start and self._delay > 0:
                time.sleep(self._delay)
            chunk = pids[start : start + _DELTA_PID_CHUNK]
            quoted = ",".join("'" + pid.replace("'", "''") + "'" for pid in chunk)
            yield from self._iter_arcgis(where=f"{pid_field} IN ({quoted})")

    # --- internals ----------------------------------------------------------------------

    def _iter_arcgis(self, *, where: str) -> Iterator[CamaRow]:
        offset = 0
        out_fields = ",".join(self._fields.keys())
        while True:
            page = self._fetch_page(where=where, out_fields=out_fields, offset=offset)
            features: list[dict[str, Any]] = page.get("features", [])
            if not features:
                return
            for feat in features:
                yield self._to_row(feat.get("attributes", {}))
            if not page.get("exceededTransferLimit") and len(features) < self._page_size:
                return
            offset += self._page_size
            if self._delay > 0:
                time.sleep(self._delay)

    def _fetch_page(self, *, where: str, out_fields: str, offset: int) -> dict[str, Any]:
        params = {
            "where": where,
            "outFields": out_fields,
            "returnGeometry": "false",
            "f": "json",
            "resultOffset": str(offset),
            "resultRecordCount": str(self._page_size),
            "orderByFields": _real_field_for(self._fields, "parcel_id") or "",
        }
        log.info("cama.fetch_page", offset=offset, page_size=self._page_size)
        resp = self._client.get(self._url, params=params)
        resp.raise_for_status()
        data: dict[str, Any] = resp.json()
        if "error" in data:  # ArcGIS returns HTTP 200 with an error body on bad queries
            raise httpx.HTTPError(f"ArcGIS error: {data['error']}")
        return data

    def _to_row(self, attrs: dict[str, Any]) -> CamaRow:
        """Map one feature's attributes (real fields) to a logical CamaRow."""
        logical = {self._fields.get(k, k): v for k, v in attrs.items()}
        return CamaRow(
            parcel_id=str(logical.get("parcel_id") or "").strip(),
            owner_name=_opt_str(logical.get("owner_name")),
            owner2_last=_opt_str(logical.get("owner2_last")),
            owner2_first=_opt_str(logical.get("owner2_first")),
            owner_mail_street=_opt_str(logical.get("owner_mail_street")),
            owner_mail_street2=_opt_str(logical.get("owner_mail_street2")),
            owner_mail_city=_opt_str(logical.get("owner_mail_city")),
            owner_mail_state=_opt_str(logical.get("owner_mail_state")),
            owner_mail_zip=_opt_str(logical.get("owner_mail_zip")),
            situs_address=_opt_str(logical.get("situs_address")),
            # BUG #4: this CAMA view has no situs-ZIP field (the situs string ends "... NC", no ZIP),
            # so situs_zip is normally None here and is enriched from the MasterAddress join at
            # ingest time (see enrich_situs_zip). If a future field map DOES map one, honor it.
            situs_zip=_opt_str(logical.get("situs_zip")),
            land_use_code=_opt_str(logical.get("land_use_code")),
            sale_date=_epoch_ms_to_date(logical.get("sale_date")),
            sale_price=_opt_float(logical.get("sale_price")),
            deed_book=_opt_str(logical.get("deed_book")),
            deed_page=_opt_str(logical.get("deed_page")),
            assessed_value=_opt_float(logical.get("assessed_value")),
            heated_sqft=None,  # not present in the v1 source (documented gap)
            year_built=None,  # not present in the v1 source (documented gap)
        )


def _real_field_for(fields: dict[str, str], logical: str) -> str | None:
    """Reverse-lookup the real source column for a logical field name."""
    for real, log_name in fields.items():
        if log_name == logical:
            return real
    return None


def _opt_str(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _opt_float(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _epoch_ms_to_date(v: Any) -> date | None:
    """ArcGIS Date fields are epoch milliseconds (UTC). Convert to a calendar date."""
    if v is None or v == "":
        return None
    try:
        return datetime.fromtimestamp(int(v) / 1000, tz=UTC).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return None
