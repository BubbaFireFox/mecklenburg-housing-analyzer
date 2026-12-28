"""CLI entrypoints for the batch pipeline (handoff §5, §7).

All heavy work is BATCH — invoked here or by the nightly scheduler, never by the API.

Commands:
  init-db        create PostGIS extension + tables
  pull-polaris   paginated POLARIS geometry pull -> staging_parcel
  pull-cama      CAMA attribute pull -> staging_cama (bulk primary; --since for REST delta)
  ingest-deeds   read deeds_raw/ bulk export -> staging_deed   (v2 — deeds deferred)
  resolve        normalize + classify owners -> derived owner/owner_parcel tables
  analytics      compute trends + multi-home + recent-movers -> derived tables
  nightly        pull-polaris -> pull-cama -> resolve -> analytics
  serve          run the FastAPI app (reads derived tables only)
  suppress       add an opt-out/takedown entry and re-run the pipeline (C2)
  suppress-apply re-run the pipeline against the current suppression list (C2)
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import structlog
import typer
import yaml

from mecklenburg_housing.config import env, load_config, load_env_file, load_field_map

# BUG #8: load .env at CLI startup so MECK_DATABASE_URL / MECK_CONFIG_DIR from the file are picked
# up. env() also does this lazily, but calling it explicitly here documents the dependency.
load_env_file()

app = typer.Typer(help="Mecklenburg housing analyzer — batch pipeline.", no_args_is_help=True)
log = structlog.get_logger(__name__)

CONFIG_DIR = Path(env("MECK_CONFIG_DIR", "config") or "config")


def _config():  # type: ignore[no-untyped-def]
    return load_config(CONFIG_DIR / "config.yaml")


def _engine_and_sessions():  # type: ignore[no-untyped-def]
    from mecklenburg_housing.db.engine import make_engine, make_session_factory

    engine = make_engine()
    return engine, make_session_factory(engine)


@app.command("init-db")
def init_db() -> None:
    """Enable PostGIS and create all tables."""
    from mecklenburg_housing.db.schema import create_all, enable_postgis

    engine, _ = _engine_and_sessions()
    enable_postgis(engine)
    create_all(engine)
    log.info("init_db.done")


@app.command("pull-polaris")
def pull_polaris(delay: float = typer.Option(0.5, help="throttle between pages (s)")) -> None:
    """Paginated POLARIS geometry pull -> staging_parcel."""
    from mecklenburg_housing.db.load_postgres import load_parcels
    from mecklenburg_housing.ingest.arcgis_client import ArcGisParcelClient

    cfg = _config()
    fmap = load_field_map(CONFIG_DIR / "field_map.yaml")["parcels_geometry"]
    client = ArcGisParcelClient(
        fmap["service_url"],
        fmap["fields"],
        page_size=cfg.ingest.polaris_page_size,
        out_sr=cfg.ingest.out_sr,
        request_delay_seconds=delay,
    )
    _, sessions = _engine_and_sessions()
    with sessions() as session:
        n = load_parcels(session, client.iter_parcels())
    log.info("pull_polaris.done", parcels=n)


@app.command("pull-cama")
def pull_cama(
    since: str | None = typer.Option(
        None, help="ISO date for a best-effort REST delta; omit for the full bulk pull"
    ),
    delay: float = typer.Option(0.5, help="throttle between pages (s)"),
) -> None:
    """CAMA attribute pull -> staging_cama. Bulk is primary; --since does an optional delta.

    Situs ZIP (BUG #4): the CAMA situs string has no ZIP, and trends group by property area, so we
    enrich each row with a real situs ZIP from the MasterAddress service (joined on PID) when that
    service is configured in field_map.yaml. If it isn't available, rows keep situs_zip=None and
    trends skip them (documented) — we never silently substitute the owner's mailing ZIP.
    """
    from mecklenburg_housing.db.load_postgres import load_cama, load_cama_delta
    from mecklenburg_housing.ingest.cama_client import CamaClient
    from mecklenburg_housing.ingest.master_address_client import (
        MasterAddressClient,
        enrich_situs_zip,
    )

    fmap = load_field_map(CONFIG_DIR / "attribute_field_map.yaml")["cama_attributes"]
    client = CamaClient(fmap, request_delay_seconds=delay)
    rows = (
        client.iter_delta(date.fromisoformat(since)) if since else client.iter_rows()
    )

    # Build the PID -> situs-ZIP map from MasterAddress (BUG #4), when configured.
    pmap = load_field_map(CONFIG_DIR / "field_map.yaml").get("master_address")
    if pmap and pmap.get("service_url"):
        try:
            pid_zip = MasterAddressClient(pmap, request_delay_seconds=delay).build_pid_zip_map()
            rows = enrich_situs_zip(rows, pid_zip)
        except Exception as exc:  # situs-ZIP enrichment is best-effort, never fatal to the pull
            log.warning("pull_cama.situs_zip_enrich_failed", error=str(exc))
    else:
        log.warning("pull_cama.no_master_address_configured")

    _, sessions = _engine_and_sessions()
    with sessions() as session:
        # A delta holds only recently sold parcels, so it must merge; load_cama would truncate first.
        n = load_cama_delta(session, rows) if since else load_cama(session, rows)
    log.info("pull_cama.done", rows=n, mode="delta" if since else "bulk")


@app.command("ingest-deeds")
def ingest_deeds() -> None:
    """Read deeds_raw/ bulk export -> staging_deed. v2 — deeds are deferred for v1."""
    raise typer.BadParameter(
        "Deeds ingestion is deferred to v2 (Kirk-confirmed). v1 movers come from CAMA "
        "last-sale-date. Wire deeds_ingest + reconcile once the §161-10 export lands."
    )


@app.command("resolve")
def resolve() -> None:
    """Normalize + classify owners -> derived owner/owner_parcel tables."""
    from mecklenburg_housing.batch import resolve_owners

    cfg = _config()
    _, sessions = _engine_and_sessions()
    with sessions() as session:
        edges = resolve_owners(session, cfg)
    log.info("resolve.done", owner_parcel_edges=edges)


@app.command("analytics")
def analytics() -> None:
    """Compute trends + multi-home + recent-movers -> derived tables."""
    from mecklenburg_housing.batch import compute_analytics

    cfg = _config()
    amap = load_field_map(CONFIG_DIR / "attribute_field_map.yaml")["cama_attributes"]
    residential = amap.get("residential_codes", [])
    _, sessions = _engine_and_sessions()
    with sessions() as session:
        counts = compute_analytics(session, cfg, residential, as_of=datetime.now().date())
    log.info("analytics.done", **counts)


@app.command("nightly")
def nightly() -> None:
    """Nightly job: pull-polaris -> pull-cama -> resolve -> analytics (throttled, §9)."""
    pull_polaris()
    pull_cama()
    resolve()
    analytics()
    log.info("nightly.done")


def _run_resolve_analytics() -> None:
    """Re-run resolve + analytics so the derived tables reflect the current suppression list."""
    from mecklenburg_housing.batch import compute_analytics, resolve_owners

    cfg = _config()
    amap = load_field_map(CONFIG_DIR / "attribute_field_map.yaml")["cama_attributes"]
    residential = amap.get("residential_codes", [])
    _, sessions = _engine_and_sessions()
    with sessions() as session:
        resolve_owners(session, cfg)
        compute_analytics(session, cfg, residential, as_of=datetime.now().date())


@app.command("suppress")
def suppress(
    parcel_id: str | None = typer.Option(None, help="parcel PID to suppress (8-char zero-padded)"),
    fingerprint: str | None = typer.Option(
        None,
        help=(
            "opaque ownerId HASH to suppress (the 32-hex-char `ownerId` shown on API rows). "
            "NEVER a raw name|address string — that is PII and would never match."
        ),
    ),
    reason: str = typer.Option("", help="documentation only; never served (e.g. 'Ch.15C ACP')"),
    apply: bool = typer.Option(True, help="re-run resolve+analytics after adding the entry"),
) -> None:
    """Add an opt-out / takedown entry to suppression.yaml, then re-run the pipeline (C2).

    Give --parcel-id and/or --fingerprint. --fingerprint MUST be the opaque `ownerId` hash from an
    API row (32 hex chars), NOT the raw name|address string: a raw value would write plaintext PII
    into the config file AND never match, silently leaving the person live. Removal is real: after
    this runs, the suppressed entity is deleted from the derived tables and absent from every
    output. Idempotent — adding an entry that already exists is a no-op.
    """
    if not parcel_id and not fingerprint:
        raise typer.BadParameter("give --parcel-id and/or --fingerprint")

    # B1: reject a raw fingerprint LOUDLY before it can be written. A raw name|address value is
    # both a PII-in-plaintext leak and a silent takedown failure (never matches the hash key).
    if fingerprint is not None:
        from mecklenburg_housing.api.suppression import (
            InvalidSuppressionFingerprint,
            validate_fingerprint,
        )

        try:
            fingerprint = validate_fingerprint(fingerprint)
        except InvalidSuppressionFingerprint as exc:
            raise typer.BadParameter(str(exc)) from exc

    cfg = _config()
    from mecklenburg_housing.api.suppression import resolve_path

    path = resolve_path(cfg.suppression, CONFIG_DIR)
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    raw = raw or {}
    entries = raw.get("suppressed") or []

    def _exists() -> bool:
        for e in entries:
            if not isinstance(e, dict):
                continue
            if fingerprint and e.get("fingerprint") == fingerprint:
                return True
            if parcel_id and e.get("parcel_id") == parcel_id:
                return True
        return False

    if _exists():
        log.info("suppress.already_present", parcel_id=parcel_id, fingerprint=fingerprint)
    else:
        entry: dict[str, str] = {}
        if parcel_id:
            entry["parcel_id"] = parcel_id
        if fingerprint:
            entry["fingerprint"] = fingerprint
        if reason:
            entry["reason"] = reason
        entries.append(entry)
        raw["suppressed"] = entries
        path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
        log.info("suppress.added", parcel_id=parcel_id, fingerprint=fingerprint, path=str(path))

    if apply:
        _run_resolve_analytics()
        log.info("suppress.applied")


@app.command("suppress-apply")
def suppress_apply() -> None:
    """Re-run resolve+analytics against the CURRENT suppression.yaml (after a hand-edit) (C2)."""
    _run_resolve_analytics()
    log.info("suppress_apply.done")


@app.command("serve")
def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Run the FastAPI app over the derived tables (read-only, masked).

    SINGLE PROCESS ONLY (B3): the rate limiter is an in-memory per-process token bucket, so this
    intentionally runs ONE uvicorn worker. Running multiple workers/replicas would multiply every
    rate limit by the worker count and reset the buckets on restart, silently weakening the
    anti-enumeration guard. To scale out horizontally, swap the limiter store for Redis behind the
    RateLimiter interface first. See README / ARCHITECTURE "Single-process constraint".
    """
    import uvicorn

    from mecklenburg_housing.api.app import create_app

    _, sessions = _engine_and_sessions()
    application = create_app(sessions, _config(), config_dir=CONFIG_DIR)
    # workers is pinned to 1 on purpose (see docstring). Passing an app instance already forces a
    # single process; we set it explicitly so the constraint is visible at the call site.
    uvicorn.run(application, host=host, port=port, workers=1)


if __name__ == "__main__":
    app()
