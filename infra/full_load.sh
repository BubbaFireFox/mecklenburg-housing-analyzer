#!/usr/bin/env bash
# =============================================================================
# full_load.sh — FULL-COUNTY production data load driver.
#
# Runs the complete ingest->resolve->analytics pipeline via the REAL CLI against
# the live county services (NO bbox — full Mecklenburg county). Designed to be
# launched DETACHED (nohup ... & / disown) and to run for HOURS.
#
#   init-db -> pull-polaris -> pull-cama -> resolve -> analytics
#
# Logs every stage start/end + row counts to infra/full_load.log and emits a
# single clear final marker line:
#     FULL_LOAD_DONE   <timestamp>     on success
#     FULL_LOAD_FAILED <stage>         on any stage failure (via trap)
#
# This script runs on the WINDOWS side (uses .venv/Scripts/meck-housing.exe).
# Row-count queries are executed inside the WSL Docker container via
# `docker exec meck-pg psql` because this Windows host has no psql client.
#
# Env is auto-loaded from .env by the CLI (BUG #8 fix). Run from project root.
# =============================================================================
set -euo pipefail

# Derive the project root from this script's own location (infra/ -> ..) so the driver is
# portable and carries no absolute local path. Override by exporting PROJECT_ROOT if needed.
PROJECT_ROOT="${PROJECT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
cd "$PROJECT_ROOT"

LOG="$PROJECT_ROOT/infra/full_load.log"
CLI="$PROJECT_ROOT/.venv/Scripts/meck-housing.exe"
WSL_DISTRO="ITSC-3146"

ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }

log() { echo "[$(ts)] $*" | tee -a "$LOG"; }

# Run a SQL query inside the container and return a single scalar (-tA = tuples only, unaligned).
q() {
  MSYS_NO_PATHCONV=1 wsl -d "$WSL_DISTRO" -- \
    docker exec meck-pg psql -U meck -d mecklenburg_housing -tAc "$1" 2>/dev/null | tr -d '\r'
}

CURRENT_STAGE="startup"
trap 'log "FULL_LOAD_FAILED ${CURRENT_STAGE}"' ERR

stage() {
  CURRENT_STAGE="$1"; shift
  log "STAGE_START ${CURRENT_STAGE}"
  "$@" 2>&1 | tee -a "$LOG"
  log "STAGE_END ${CURRENT_STAGE}"
}

log "================================================================"
log "FULL_LOAD_BEGIN full-county production load"
log "cli=$CLI"
log "================================================================"

# ---- 1. init-db --------------------------------------------------------------
stage "init-db" "$CLI" init-db

# ---- 2. pull-polaris (full county geometry) ----------------------------------
# Bad-geometry parcels degrade to geom=NULL (BUG #1 fix); must NOT abort.
stage "pull-polaris" "$CLI" pull-polaris
log "COUNT staging_parcel total=$(q 'select count(*) from staging_parcel;') with_geom=$(q 'select count(geom) from staging_parcel;')"

# ---- 3. pull-cama (full county + MasterAddress situs-ZIP enrichment) ----------
# Condo dup-PIDs preserved (BUG #3 fix); situs ZIP enriched (BUG #4 fix).
stage "pull-cama" "$CLI" pull-cama
log "COUNT staging_cama rows=$(q 'select count(*) from staging_cama;') distinct_pid=$(q 'select count(distinct parcel_id) from staging_cama;') with_situs_zip=$(q 'select count(situs_zip) from staging_cama;')"

# ---- 4. resolve --------------------------------------------------------------
stage "resolve" "$CLI" resolve
log "COUNT owner total=$(q 'select count(*) from owner;') individual=$(q $'select count(*) from owner where entity_type=\'INDIVIDUAL\';') entity=$(q $'select count(*) from owner where entity_type=\'ENTITY\';')"
log "COUNT owner_parcel edges=$(q 'select count(*) from owner_parcel;')"

# ---- 5. analytics ------------------------------------------------------------
stage "analytics" "$CLI" analytics

# ---- Final per-stage row-count summary --------------------------------------
log "================================================================"
log "SUMMARY row counts"
log "  staging_parcel           : $(q 'select count(*) from staging_parcel;') (with_geom=$(q 'select count(geom) from staging_parcel;'))"
log "  staging_cama             : $(q 'select count(*) from staging_cama;') (distinct_pid=$(q 'select count(distinct parcel_id) from staging_cama;'), situs_zip=$(q 'select count(situs_zip) from staging_cama;'))"
log "  owner INDIVIDUAL         : $(q $'select count(*) from owner where entity_type=\'INDIVIDUAL\';')"
log "  owner ENTITY             : $(q $'select count(*) from owner where entity_type=\'ENTITY\';')"
log "  owner_parcel edges       : $(q 'select count(*) from owner_parcel;')"
log "  multi_home_flag total    : $(q 'select count(*) from multi_home_flag;')"
log "    tier 2                 : $(q $'select count(*) from multi_home_flag where tier=\'2\';')"
log "    tier 3-5               : $(q $'select count(*) from multi_home_flag where tier=\'3-5\';')"
log "    tier 6+                : $(q $'select count(*) from multi_home_flag where tier=\'6+\';')"
log "  recent_mover_flag total  : $(q 'select count(*) from recent_mover_flag;')"
log "    is_recent=true         : $(q 'select count(*) from recent_mover_flag where is_recent;')"
log "  trend_bucket total       : $(q 'select count(*) from trend_bucket;')"
log "    sample_size>=5         : $(q 'select count(*) from trend_bucket where sample_size>=5;')"
log "================================================================"

log "FULL_LOAD_DONE $(ts)"
