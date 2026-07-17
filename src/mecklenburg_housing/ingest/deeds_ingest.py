"""Register of Deeds ingest — reads a LOCAL FILE DROP from deeds_raw/ (handoff §2b).

NOT a live call. The bulk deed export is a paid request under N.C.G.S. §161-10, arranged
through the Register of Deeds office. Do NOT scrape the meckrod.manatron.com portal to
evade the fee or its ToS. Building against a file drop decouples the pipeline from the
acquisition process — Kirk can start the §161-10 request in parallel.

This is the ONLY source that supports frequent-mover detection: the grantor/grantee chain
reconstructs each person's buy -> sell sequence. Coverage begins March 1990 (online index).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import structlog

from mecklenburg_housing.types import DeedRecord

log = structlog.get_logger(__name__)


class DeedsIngest:
    """Reads every export file under deeds_raw/ and yields typed conveyance ``DeedRecord``s.

    Real column names + file format are TODO until a sample export lands
    (config/deeds_field_map.yaml). Document-type filtering (conveyances only) is applied by
    the analytics layer using config.deeds.conveyance_doc_types / exclude_doc_types, so this
    ingest yields raw rows and does not silently drop anything.
    """

    def __init__(self, source_dir: Path, field_map: dict[str, Any]) -> None:
        self._dir = source_dir
        self._field_map = field_map  # deeds block (file_format, fields, ...)

    def iter_records(self) -> Iterator[DeedRecord]:
        """Yield one DeedRecord per row across all files in the drop directory.

        TODO(sample): dispatch on field_map["file_format"] ("csv" | "fixed_width" |
        "pipe_delimited"), map real -> logical via field_map["fields"], parse record_date
        and consideration, and normalize grantor/grantee later in normalize.py.
        Raises until the format + columns are confirmed against a real sample.
        """
        raise NotImplementedError(
            "Deed export format unknown — drop a sample in deeds_raw/ and fill "
            "config/deeds_field_map.yaml TODOs"
        )
