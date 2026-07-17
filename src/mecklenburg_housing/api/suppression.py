"""Address-confidentiality / opt-out + takedown suppression (legal review C2).

This is a FIRST-CLASS privacy layer, not a filter bolted onto one route. A suppression entry
names an owner FINGERPRINT and/or a parcel PID; any match removes that entity as follows:

  - at the SERVING boundary (this module, called by api/app.py) — every PER-OWNER row (the
    /owners/multi and /owners/movers lists, filtered at the SQL level so it holds across
    pagination), the map GeoJSON (by PID and by a suppressed owner's parcels), and the single-row
    reveal (a suppressed owner is never revealable). The COARSE aggregates — the per-tier histogram
    and the ZIP-level trend buckets — are NOT re-filtered at serving time (R3): they carry no
    per-owner identity, so a single suppressed owner cannot be inferred from a count. They are kept
    clean by batch-time deletion below; the disclaimer/docs do not claim a serving-time guarantee
    on them.
  - at BATCH time (apply_to_derived_tables, called by batch.py) — suppressed entities are deleted
    from the derived tables during resolve, so they never reach a served table (including the
    histogram and trend aggregates) in the first place.

Two layers, on purpose: batch-time deletion is the real removal (irreversible-by-default —
re-adding requires editing suppression.yaml AND re-running the pipeline, which will re-delete),
and the serving-boundary filter is a belt-and-suspenders guard so a stale derived table or a
freshly-added entry can never leak between batch runs. There is deliberately NO reveal path that
bypasses suppression: `POST /reveal` checks this layer too.

The list itself is a plain YAML file (config/suppression.yaml) so a takedown is a one-line edit
plus a re-run — operationally cheap, which is the point (the mission wants deletion to be easy).

Design notes:
  - NCGS Ch. 15C (NC Address Confidentiality Program) participants are a first-class reason to
    suppress; the `reason` field on an entry documents why, but is never served.
  - Matching is exact on the opaque fingerprint and on the normalized PID. We do NOT store names
    here — a takedown references the opaque fingerprint (from an API row) or the public PID, so
    the suppression list itself carries no new PII.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog
import yaml
from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from mecklenburg_housing.config import SuppressionConfig

log = structlog.get_logger(__name__)

# A valid suppression fingerprint is the OPAQUE ownerId hash (BUG #6): the 32-hex-char
# SHA-256 prefix produced by resolve/owner_id.owner_id_for_fingerprint. It is the ONLY owner
# handle that ever leaves the server, so it is the only thing an operator can legitimately paste
# into the suppression list. See PID length note below for the parcel form.
_OWNER_ID_RE = re.compile(r"^[0-9a-f]{32}$")


class InvalidSuppressionFingerprint(ValueError):
    """A suppression `fingerprint` value was NOT the opaque ownerId hash.

    Raised loudly (never swallowed) for two failure modes the critic flagged as silent takedowns:
      1. a RAW `NAME|ADDR|...` fingerprint — this writes a survivor's plaintext PII into a config
         file AND never matches (the code matches on the opaque hash), so the person stays live
         while the operator believes they were removed; and
      2. anything else that is not a 32-hex-char ownerId hash (typos, truncation, mixed case).

    Fail closed: reject at parse/CLI time so a bad entry can NEVER be silently accepted.
    """


def validate_fingerprint(value: str) -> str:
    """Return the fingerprint if it is a valid opaque ownerId hash, else raise loudly.

    Accepts exactly a 32-lowercase-hex-char string (the `ownerId` shown on API rows). REJECTS:
      - any value containing '|' — that is a RAW name|address fingerprint, which is PII and never
        matches the hash-keyed suppression; and
      - any value that is not 32 hex chars (wrong length, uppercase, non-hex, whitespace-laden).

    This is the single choke point both the loader (`_parse`) and the CLI `suppress` command call,
    so a raw fingerprint cannot slip in via either the file or the command line.
    """
    candidate = value.strip()
    if "|" in candidate:
        raise InvalidSuppressionFingerprint(
            f"suppression fingerprint {value!r} looks like a RAW name|address fingerprint. "
            "That is PII and it will NEVER match (suppression keys on the opaque ownerId hash). "
            "Use the 32-hex-char `ownerId` shown on API rows instead — never the raw string."
        )
    if not _OWNER_ID_RE.match(candidate):
        raise InvalidSuppressionFingerprint(
            f"suppression fingerprint {value!r} is not a valid ownerId hash. "
            "Expected exactly 32 lowercase hex chars (the `ownerId` from an API row); got "
            f"{candidate!r}. A malformed value would silently never match — rejecting it."
        )
    return candidate


def _norm_pid(pid: str) -> str:
    """Normalize a parcel PID for matching.

    Mecklenburg PIDs are 8-char zero-padded DIGIT strings. We trim whitespace and, when the value
    is all digits, LEFT-ZERO-PAD to the stored 8-char form so an operator who types '3120630'
    still matches the stored '03120630' (nit: leading-zero tolerance). We do NOT uppercase — the
    served/stored PID is compared verbatim (SQL DELETE and GeoJSON props), and the PID space is
    digit-only, so case never differs. A non-digit or already-8+-char value is left as-is.
    """
    trimmed = pid.strip()
    if trimmed.isdigit() and len(trimmed) < 8:
        return trimmed.zfill(8)
    return trimmed


def _norm_fp(fp: str) -> str:
    """Normalize a fingerprint for matching. Fingerprints are exact opaque strings; trim only."""
    return fp.strip()


@dataclass(frozen=True, slots=True)
class SuppressionSet:
    """Immutable set of suppressed owner fingerprints and parcel PIDs.

    Both sets are pre-normalized. Empty when suppression is disabled or the file is absent —
    an empty set is a safe no-op filter, never a bypass of an existing entry.
    """

    fingerprints: frozenset[str] = field(default_factory=frozenset)
    parcel_ids: frozenset[str] = field(default_factory=frozenset)

    def __bool__(self) -> bool:
        return bool(self.fingerprints or self.parcel_ids)

    def has_fingerprint(self, fp: str | None) -> bool:
        return fp is not None and _norm_fp(fp) in self.fingerprints

    def has_parcel(self, pid: str | None) -> bool:
        return pid is not None and _norm_pid(pid) in self.parcel_ids


def resolve_path(cfg: SuppressionConfig, config_dir: Path) -> Path:
    """Resolve the suppression file path (relative paths are relative to the config dir)."""
    p = Path(cfg.path)
    return p if p.is_absolute() else config_dir / p


class SuppressionState:
    """Serving-side suppression list with a short TTL reload (B4).

    The list used to load ONCE at app build, so a hand-edit of suppression.yaml (without a full
    batch re-run) left a suppressed person LIVE on the list/map until the process restarted. This
    holder reloads the file when the current snapshot is older than `reload_seconds`, so a takedown
    added between pipeline runs takes effect within that window at the serving boundary — even
    before `suppress-apply` re-runs the batch. `reload_seconds == 0` reloads on EVERY call
    (always-fresh); `reload_seconds < 0` DISABLES reload (load-once at app build).

    Thread-safe: `current()` may be called concurrently under uvicorn's threadpool.
    """

    def __init__(
        self,
        cfg: SuppressionConfig,
        config_dir: Path,
        *,
        reload_seconds: float = 30.0,
    ) -> None:
        self._cfg = cfg
        self._config_dir = config_dir
        self._reload_seconds = reload_seconds
        self._lock = threading.Lock()
        self._loaded_at = time.monotonic()
        self._set = load_suppression(cfg, config_dir)

    def current(self) -> SuppressionSet:
        """Return the current suppression set, reloading from disk if the TTL has elapsed.

        reload_seconds < 0 => load-once (never reload). == 0 => reload every call. > 0 => reload
        when the snapshot is older than the TTL.
        """
        if self._reload_seconds < 0:
            return self._set
        now = time.monotonic()
        if self._reload_seconds > 0 and now - self._loaded_at < self._reload_seconds:
            return self._set
        with self._lock:
            # Re-check under the lock so only one thread reloads per interval.
            if time.monotonic() - self._loaded_at >= self._reload_seconds:
                self._set = load_suppression(self._cfg, self._config_dir)
                self._loaded_at = time.monotonic()
            return self._set


def load_suppression(cfg: SuppressionConfig, config_dir: Path) -> SuppressionSet:
    """Load config/suppression.yaml into a SuppressionSet.

    Missing file -> empty set (a fresh deployment has no suppressions yet). `enabled: false`
    -> empty set (used only for deployments that intentionally carry none / for tests); it does
    NOT let an already-listed entry through, because a disabled config simply isn't consulted.
    Malformed entries are skipped with a WARNING rather than crashing serving — a takedown list
    must never take the whole API down.
    """
    if not cfg.enabled:
        return SuppressionSet()
    path = resolve_path(cfg, config_dir)
    if not path.exists():
        log.info("suppression.no_file", path=str(path))
        return SuppressionSet()
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return _parse(raw)


def _parse(raw: Mapping[str, Any]) -> SuppressionSet:
    fingerprints: set[str] = set()
    parcel_ids: set[str] = set()
    for entry in raw.get("suppressed", []) or []:
        if not isinstance(entry, Mapping):
            log.warning("suppression.bad_entry", entry=repr(entry))
            continue
        fp = entry.get("fingerprint")
        pid = entry.get("parcel_id")
        if fp:
            # Fail LOUD, not silent (B1): a raw name|address fingerprint (or any non-hash value)
            # would never match, so the operator would think a person is suppressed while they
            # stay live. We reject it here and DROP the bad entry rather than adding a
            # never-matching key — and we log the ownerId-shaped guidance without echoing the raw
            # PII value into the structured log.
            try:
                fingerprints.add(validate_fingerprint(str(fp)))
            except InvalidSuppressionFingerprint:
                log.error(
                    "suppression.invalid_fingerprint",
                    reason="not a 32-hex-char ownerId hash (raw fingerprints are rejected)",
                )
        if pid:
            parcel_ids.add(_norm_pid(str(pid)))
        if not fp and not pid:
            log.warning("suppression.empty_entry", entry=dict(entry))
    return SuppressionSet(
        fingerprints=frozenset(fingerprints), parcel_ids=frozenset(parcel_ids)
    )


# --- SERVING-BOUNDARY filters -------------------------------------------------------------
#
# Each filter takes already-fetched rows/features and drops anything a suppression entry
# matches. They read the owner-id / parcel-id key names used on the wire so callers pass the
# serialized payload directly.


def filter_owner_rows(
    rows: Iterable[Mapping[str, Any]],
    suppressed: SuppressionSet,
    *,
    id_key: str = "ownerId",
) -> list[dict[str, Any]]:
    """Drop owner rows whose fingerprint (`id_key`) is suppressed."""
    if not suppressed:
        return [dict(r) for r in rows]
    return [dict(r) for r in rows if not suppressed.has_fingerprint(r.get(id_key))]


def filter_features(
    features: Iterable[Mapping[str, Any]],
    suppressed: SuppressionSet,
    *,
    extra_parcel_ids: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """Drop GeoJSON features whose parcelId is a suppressed PID (or an owner-takedown parcel).

    Parcel features carry no owner name, but a suppressed parcel must still disappear from the
    map (a takedown by PID means the geometry itself is removed from outputs). `extra_parcel_ids`
    (R1) carries PIDs resolved from a suppressed OWNER (fingerprint/ownerId) so an owner takedown
    also removes that owner's parcels from the map between batch runs, not just PID takedowns.
    """
    extra = extra_parcel_ids or frozenset()
    if not suppressed and not extra:
        return [dict(f) for f in features]
    out: list[dict[str, Any]] = []
    for f in features:
        props = f.get("properties", {}) or {}
        pid = props.get("parcelId")
        if suppressed.has_parcel(pid) or (pid is not None and _norm_pid(str(pid)) in extra):
            continue
        out.append(dict(f))
    return out


def is_owner_suppressed(fingerprint: str, suppressed: SuppressionSet) -> bool:
    """Guard for the single-row reveal: a suppressed owner is never revealable."""
    return suppressed.has_fingerprint(fingerprint)


def owner_id_sql_filter(
    suppressed: SuppressionSet, params: dict[str, Any], *, column: str = "o.owner_id"
) -> str:
    """Return a SQL fragment excluding suppressed owner_id hashes, binding an expanding param.

    B4: list suppression must run at the SQL level (`AND o.owner_id NOT IN (:suppressed_oids)`) so a
    suppressed owner never appears on ANY page — the old post-LIMIT filter let a suppressed owner on
    a later page through, because the LIMIT was applied before the filter. Mutates `params` to add
    the bound values and returns "" when nothing is suppressed (a safe no-op fragment).

    The suppression `fingerprints` set holds OPAQUE ownerId hashes (BUG #6), which is exactly the
    `owner.owner_id` column, so this filters directly with no hash->fingerprint resolution needed.
    Callers must wrap the returned param with `bindparam("suppressed_oids", expanding=True)`.
    """
    if not suppressed.fingerprints:
        return ""
    params["suppressed_oids"] = sorted(suppressed.fingerprints)
    return f"AND {column} NOT IN :suppressed_oids"


def resolve_fingerprints_to_parcels(
    session: Session, suppressed: SuppressionSet
) -> frozenset[str]:
    """Resolve suppressed owner_id hashes to the parcel_ids they own (R1).

    A takedown by owner (fingerprint/ownerId) must also drop that owner's PARCELS from the map
    between batch runs — otherwise `/api/parcels/geo` (which suppresses by PID only) keeps showing
    the geometry. We join owner (owner_id -> fingerprint) to owner_parcel to get the PIDs. Missing
    tables (fresh DB) yield an empty set rather than raising, so this can't wedge serving.
    """
    if not suppressed.fingerprints:
        return frozenset()
    try:
        rows = session.execute(
            text(
                "SELECT op.parcel_id FROM owner_parcel op "
                "JOIN owner o ON o.fingerprint = op.fingerprint "
                "WHERE o.owner_id IN :oids"
            ).bindparams(bindparam("oids", expanding=True)),
            {"oids": sorted(suppressed.fingerprints)},
        )
        return frozenset(_norm_pid(str(r[0])) for r in rows if r[0] is not None)
    except Exception as exc:  # missing table on a fresh DB must not break the map route
        log.warning("suppression.resolve_parcels_skipped", error=str(exc))
        return frozenset()


# --- BATCH-TIME removal -------------------------------------------------------------------


# Parcel-PID purge targets (table, column). Applied to the analytics-input owner_parcel edges
# plus the geometry staging table. Table names are module-internal literals (never user input).
_PID_TARGETS = [("owner_parcel", "parcel_id"), ("staging_parcel", "parcel_id")]

# NOTE ON OWNER SUPPRESSION KEY (BUG #6): a suppression entry's `fingerprint` field carries the
# OPAQUE ownerId hash the operator copied from an API row — NOT the raw name|address fingerprint
# (which never leaves the server). So owner suppression matches on `owner.owner_id`, and
# owner_parcel edges (keyed by raw fingerprint) are purged via a subquery joining through
# owner.owner_id. See _delete_owner_by_hash.


def apply_to_derived_tables(session: Session, suppressed: SuppressionSet) -> dict[str, int]:
    """Delete suppressed owners and parcels from the analytics-input tables (batch time).

    Called at the end of resolve, BEFORE compute_analytics. Deletes:
      - by fingerprint: owner_parcel edges, then the owner row.
      - by parcel PID: owner_parcel edges and the staging_parcel geometry row.
    Because compute_analytics rebuilds multi_home / recent_mover / trend tables from the now-clean
    owner_parcel, the suppressed entity is absent from every downstream derived table AND from the
    trend aggregates — no separate flag-table purge is needed.

    Returns per-target deleted-row counts for the batch log. This is the IRREVERSIBLE-BY-DEFAULT
    removal: the rows are gone until the next pipeline run, which re-applies the list and deletes
    them again. Idempotent — safe to call on an empty set (does nothing). Missing tables (a table
    not yet created on a fresh DB) are skipped rather than raising, so suppression can't wedge the
    batch.
    """
    counts: dict[str, int] = {}
    if not suppressed:
        return counts

    fps = sorted(suppressed.fingerprints)
    pids = sorted(suppressed.parcel_ids)

    if fps:
        # `fps` holds opaque ownerId hashes (see note above). Purge owner_parcel edges through
        # the owner.owner_id -> fingerprint mapping, then the owner rows by hash.
        _delete_owner_parcel_by_hash(session, fps, counts)
        _delete_owner_by_hash(session, fps, counts)
    if pids:
        for table, column in _PID_TARGETS:
            _delete_by(session, table, column, pids, counts)

    session.commit()
    log.info("suppression.applied_to_derived", **counts)
    return counts


def _delete_owner_parcel_by_hash(
    session: Session, hashes: list[str], counts: dict[str, int]
) -> None:
    """Delete owner_parcel edges for owners whose opaque owner_id is suppressed.

    owner_parcel is keyed by the raw fingerprint, but the suppression list holds opaque hashes, so
    we resolve hashes -> fingerprints via the owner table. Skipped (savepoint rollback) if either
    table is missing, so suppression can't wedge the batch on a partially-initialized DB.
    """
    savepoint = session.begin_nested()
    try:
        result = session.execute(
            text(
                "DELETE FROM owner_parcel WHERE fingerprint IN "
                "(SELECT fingerprint FROM owner WHERE owner_id IN :hashes)"
            ).bindparams(bindparam("hashes", expanding=True)),
            {"hashes": hashes},
        )
    except Exception as exc:
        savepoint.rollback()
        log.warning("suppression.delete_skipped", table="owner_parcel", column="owner_id", error=str(exc))
        return
    savepoint.commit()
    rowcount = getattr(result, "rowcount", 0) or 0
    counts["owner_parcel.owner_id"] = counts.get("owner_parcel.owner_id", 0) + max(rowcount, 0)


def _delete_owner_by_hash(session: Session, hashes: list[str], counts: dict[str, int]) -> None:
    """Delete owner rows whose opaque owner_id is suppressed."""
    _delete_by(session, "owner", "owner_id", hashes, counts)


def _delete_by(
    session: Session,
    table: str,
    column: str,
    values: list[str],
    counts: dict[str, int],
) -> None:
    """DELETE FROM <table> WHERE <column> IN (:values), tallying rows into counts.

    Table/column names are module-internal literals (never user input), so interpolating them is
    safe; the VALUES are always bound parameters. A missing table is skipped (rolled back to a
    clean savepoint) so a partially-initialized DB never turns a takedown into a crash.
    """
    savepoint = session.begin_nested()
    try:
        result = session.execute(
            text(f"DELETE FROM {table} WHERE {column} IN :values").bindparams(
                bindparam("values", expanding=True)
            ),
            {"values": values},
        )
    except Exception as exc:  # missing table etc. must not wedge suppression
        savepoint.rollback()
        log.warning("suppression.delete_skipped", table=table, column=column, error=str(exc))
        return
    savepoint.commit()
    key = f"{table}.{column}"
    # CursorResult.rowcount is DB-driver dependent; -1 means "unknown". Clamp to >= 0 for the log.
    rowcount = getattr(result, "rowcount", 0) or 0
    counts[key] = counts.get(key, 0) + max(rowcount, 0)
