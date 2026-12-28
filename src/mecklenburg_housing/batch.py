"""Batch orchestration: resolve + analytics -> derived tables (handoff §5, D2).

This is the ONLY place identity resolution and analytics run. The API never imports it. The
CLI calls these functions; the nightly scheduler chains them after ingest.

Flow (v1, deeds deferred):
    staging_cama ─► resolve_owners ─► owner + owner_parcel (derived)
    owner_parcel ─► compute_analytics ─► multi_home_flag / recent_mover_flag / trend_bucket

Everything reads staging tables and rewrites derived tables in full — idempotent re-runs.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import structlog
from sqlalchemy import text
from sqlalchemy.orm import Session

from mecklenburg_housing.analytics.frequent_movers import compute_recent_movers
from mecklenburg_housing.analytics.multi_home import compute_multi_home
from mecklenburg_housing.analytics.trends import (
    one_row_per_sale,
    price_per_sqft_by_area,
    sales_volume_velocity,
)
from mecklenburg_housing.analytics.turnover import compute_turnover_forecast
from mecklenburg_housing.api import suppression as supp
from mecklenburg_housing.config import AppConfig, env
from mecklenburg_housing.resolve import normalize
from mecklenburg_housing.resolve.classify import classify_entity
from mecklenburg_housing.resolve.owner_id import owner_id_for_fingerprint
from mecklenburg_housing.types import EntityType

log = structlog.get_logger(__name__)


def _config_dir() -> Path:
    """Resolve the config directory the same way the CLI does (MECK_CONFIG_DIR or ./config)."""
    return Path(env("MECK_CONFIG_DIR", "config") or "config")


def resolve_owners(session: Session, cfg: AppConfig) -> int:
    """Resolve owners from staging_cama into the derived `owner` + `owner_parcel` tables.

    For each CAMA row: split multi-owner strings, normalize each name, build the shared mailing
    fingerprint, classify entity_type, and record one owner_parcel edge per (fingerprint,
    parcel). Owners table is de-duplicated on fingerprint. Returns owner_parcel edge count.

    `owner_parcel` is created on demand (not an ORM model) because it's a pure derived join
    table the analytics step reads; keeping it here avoids leaking analytics shape into models.
    """
    session.execute(text("TRUNCATE TABLE owner CASCADE"))
    session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS owner_parcel (
                fingerprint TEXT NOT NULL,
                parcel_id   TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                land_use_code TEXT,
                situs_zip   TEXT,
                assessed_value DOUBLE PRECISION,
                sale_date   DATE,
                sale_price  DOUBLE PRECISION,
                PRIMARY KEY (fingerprint, parcel_id)
            )
            """
        )
    )
    session.execute(text("TRUNCATE TABLE owner_parcel"))

    rows = session.execute(
        text(
            """
            SELECT parcel_id, owner_name, owner_mail_street, owner_mail_city,
                   owner_mail_state, owner_mail_zip, situs_address, situs_zip, land_use_code,
                   assessed_value, sale_date, sale_price
            FROM staging_cama
            WHERE owner_name IS NOT NULL
            """
        )
    ).mappings()

    owners: dict[str, tuple[str, str]] = {}  # fingerprint -> (normalized_name, entity_type)
    edges: list[dict[str, object]] = []
    for r in rows:
        resolved = normalize.resolve_owner(
            r["owner_name"],
            r["owner_mail_street"],
            r["owner_mail_city"],
            r["owner_mail_state"],
            r["owner_mail_zip"],
            cfg.identity,
            lambda s: classify_entity(s, cfg.entity_filter.entity_keywords),
        )
        for fp in resolved:
            owners[fp.fingerprint] = (fp.normalized_name, fp.entity_type.value)
            edges.append(
                {
                    "fingerprint": fp.fingerprint,
                    "parcel_id": r["parcel_id"],
                    "entity_type": fp.entity_type.value,
                    "land_use_code": r["land_use_code"],
                    # Prefer the real situs ZIP from the MasterAddress join (BUG #4); only fall back
                    # to a tail-of-situs-string parse (which is NULL for the real "... NC" strings).
                    # We never fall back to the owner's MAILING ZIP — that's a different place.
                    "situs_zip": r["situs_zip"] or _situs_zip(r["situs_address"]),
                    "assessed_value": r["assessed_value"],
                    "sale_date": r["sale_date"],
                    "sale_price": r["sale_price"],
                }
            )

    if owners:
        # owner_id is the OPAQUE hash of the fingerprint (BUG #6). It is the only owner identifier
        # ever exposed as `ownerId`; the raw fingerprint (name + mailing address) stays server-side.
        session.execute(
            text(
                "INSERT INTO owner (fingerprint, owner_id, normalized_name, entity_type) "
                "VALUES (:fingerprint, :owner_id, :normalized_name, :entity_type) "
                "ON CONFLICT (fingerprint) DO NOTHING"
            ),
            [
                {
                    "fingerprint": fp,
                    "owner_id": owner_id_for_fingerprint(fp),
                    "normalized_name": name,
                    "entity_type": et,
                }
                for fp, (name, et) in owners.items()
            ],
        )
    if edges:
        session.execute(
            text(
                "INSERT INTO owner_parcel (fingerprint, parcel_id, entity_type, land_use_code, "
                "situs_zip, assessed_value, sale_date, sale_price) VALUES "
                "(:fingerprint, :parcel_id, :entity_type, :land_use_code, :situs_zip, "
                ":assessed_value, :sale_date, :sale_price) ON CONFLICT DO NOTHING"
            ),
            edges,
        )
    session.commit()

    # C2 suppression at BATCH time: delete opt-out / takedown owners+parcels from the derived
    # tables so they never reach analytics or serving. This runs here (right after owners load,
    # before compute_analytics) so a suppressed fingerprint is gone before it can be tiered,
    # flagged, or aggregated. Removal is real — it's a DELETE, not a hidden flag.
    suppressed = supp.load_suppression(cfg.suppression, _config_dir())
    if suppressed:
        deleted = supp.apply_to_derived_tables(session, suppressed)
        log.info("resolve.suppression_applied", **deleted)
    return len(edges)


def _situs_zip(situs: str | None) -> str | None:
    """FALLBACK ZIP extraction from a free-form situs string ('... CHARLOTTE NC 28211').

    BUG #4: the real Mecklenburg situs strings end "... CHARLOTTE NC" with NO ZIP, so this returns
    None for them — which is exactly why the primary situs ZIP comes from the MasterAddress join
    (staging_cama.situs_zip). This parse is kept only for the rare row that DOES carry a trailing
    ZIP; it is never the sole source of the trend area key.
    """
    if not situs:
        return None
    import re

    m = re.search(r"(\d{5})(?:-\d{4})?\s*$", situs.strip())
    return m.group(1) if m else None


def compute_analytics(
    session: Session,
    cfg: AppConfig,
    residential_codes: list[str],
    as_of: date | None = None,
) -> dict[str, int]:
    """Compute multi-home, recent-mover, and trend derived tables from owner_parcel.

    Restricts multi-home + recent-movers to INDIVIDUAL owners of RESIDENTIAL parcels (handoff
    §4b/§4c). Trends run over residential sales grouped by situs ZIP. Returns row counts.
    """
    as_of = as_of or date.today()
    df = pd.read_sql(text("SELECT * FROM owner_parcel"), session.connection())

    residential_set = {c.upper() for c in residential_codes}
    is_individual = df["entity_type"] == EntityType.INDIVIDUAL.value
    is_residential = df["land_use_code"].fillna("").str.upper().isin(residential_set)
    resi_indiv = df[is_individual & is_residential].copy()

    counts: dict[str, int] = {}

    # --- multi-home (handoff §4b) ---
    mh_input = resi_indiv.rename(columns={})[
        ["fingerprint", "parcel_id", "assessed_value", "situs_zip"]
    ]
    mh = compute_multi_home(mh_input, cfg.multi_home)
    session.execute(text("TRUNCATE TABLE multi_home_flag CASCADE"))
    session.execute(text("TRUNCATE TABLE multi_home_parcel"))
    for _, row in mh.iterrows():
        session.execute(
            text(
                "INSERT INTO multi_home_flag (fingerprint, tier, parcel_count, "
                "total_assessed_value, geographic_spread) VALUES "
                "(:fp, :tier, :cnt, :val, :spread)"
            ),
            {
                "fp": row["fingerprint"],
                "tier": row["tier"],
                "cnt": int(row["parcel_count"]),
                "val": float(row["total_assessed_value"]),
                "spread": int(row["geographic_spread"]),
            },
        )
        for pid in row["parcel_ids"]:
            session.execute(
                text(
                    "INSERT INTO multi_home_parcel (fingerprint, parcel_id) "
                    "VALUES (:fp, :pid)"
                ),
                {"fp": row["fingerprint"], "pid": pid},
            )
    counts["multi_home_flag"] = len(mh)

    # --- recent movers (v1: CAMA last-sale-date only) ---
    movers = compute_recent_movers(
        (
            (r["fingerprint"], r["parcel_id"], r["sale_date"])
            for _, r in resi_indiv.iterrows()
        ),
        cfg.frequent_mover,
        as_of,
    )
    session.execute(text("TRUNCATE TABLE recent_mover_flag"))
    for m in movers:
        session.execute(
            text(
                "INSERT INTO recent_mover_flag (fingerprint, parcel_id, recent_sale, "
                "years_since_sale, is_recent) VALUES (:fp, :pid, :rs, :ys, :ir)"
            ),
            {
                "fp": m.fingerprint,
                "pid": m.parcel_id,
                "rs": m.recent_sale,
                "ys": m.years_since_sale,
                "ir": m.is_recent,
            },
        )
    counts["recent_mover_flag"] = len(movers)

    # --- trends (handoff §4a): residential sales by situs ZIP ---
    # One row per sale, not per owner, so co-owned homes are not counted twice.
    sales = one_row_per_sale(resi_indiv)[["situs_zip", "sale_date", "sale_price"]].copy()
    sales = sales.rename(columns={"situs_zip": "area"})
    sales["heated_sqft"] = None  # not in v1 source; ppsf will be empty (documented gap)
    ppsf = price_per_sqft_by_area(sales, cfg.trends)
    vol = sales_volume_velocity(sales, cfg.trends)
    trend = pd.concat([ppsf, vol], ignore_index=True)
    trend = trend[trend["area"].notna() & (trend["area"] != "")]
    session.execute(text("TRUNCATE TABLE trend_bucket"))
    for _, row in trend.iterrows():
        session.execute(
            text(
                "INSERT INTO trend_bucket (area, period, metric, value, sample_size) "
                "VALUES (:area, :period, :metric, :value, :n)"
            ),
            {
                "area": row["area"],
                "period": row["period"],
                "metric": row["metric"],
                "value": float(row["value"]),
                "n": int(row["sample_size"]),
            },
        )
    counts["trend_bucket"] = len(trend)

    # --- turnover forecast (aggregate; mission-aligned prediction) ---
    # Denominator is HOUSING STOCK: all RESIDENTIAL parcels by situs ZIP, regardless of owner
    # entity type (a truer market-turnover rate than individual-only). This is a per-AREA rate with
    # no per-owner identity, so entities are fine to include here (unlike the multi-home/mover views).
    turnover_input = df[is_residential][["situs_zip", "parcel_id", "sale_date"]].copy()
    turnover_input = turnover_input.rename(columns={"situs_zip": "area"})
    turnover = compute_turnover_forecast(turnover_input, cfg.turnover, as_of)
    session.execute(text("TRUNCATE TABLE turnover_forecast"))
    for _, row in turnover.iterrows():
        session.execute(
            text(
                "INSERT INTO turnover_forecast (area, parcel_base, observed_annual_rate, "
                "baseline_annual_rate, projected_annual_rate, projected_sales, sample_size) "
                "VALUES (:area, :base, :obs, :base_rate, :proj, :sales, :n)"
            ),
            {
                "area": row["area"],
                "base": int(row["parcel_base"]),
                "obs": float(row["observed_annual_rate"]),
                "base_rate": float(row["baseline_annual_rate"]),
                "proj": float(row["projected_annual_rate"]),
                "sales": float(row["projected_sales"]),
                "n": int(row["sample_size"]),
            },
        )
    counts["turnover_forecast"] = len(turnover)

    session.commit()
    return counts
