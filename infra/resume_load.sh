#!/usr/bin/env bash
# =============================================================================
# resume_load.sh — RESUME the full-county load after an infra interruption.
#
# The first full_load.sh run completed init-db + pull-polaris (396,121 parcels
# persisted in the meck_pgdata volume) but died during pull-cama when the WSL
# distro/container was reaped (keepalive lifecycle bug). Since staging_parcel
# survived, this resumes from pull-cama and skips the completed stages:
#
#   pull-cama -> resolve -> analytics
#
# Markers: RESUME_LOAD_DONE <ts> on success, RESUME_LOAD_FAILED <stage> on error.
# Mirrors full_load.sh patterns. Run from project root; env auto-loads from .env.
# =============================================================================
set -euo pipefail

# Derive the project root from this script's own location (infra/ -> ..) so the driver is
# portable and carries no absolute local path. Override by exporting PROJECT_ROOT if needed.
PROJECT_ROOT="${PROJECT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
cd "$PROJECT_ROOT"

LOG="$PROJECT_ROOT/infra/resume_load.log"
CLI="$PROJECT_ROOT/.venv/Scripts/meck-housing.exe"
WSL_DISTRO="ITSC-3146"

ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
log() { echo "[$(ts)] $*" | tee -a "$LOG"; }

q() {
  MSYS_NO_PATHCONV=1 wsl -d "$WSL_DISTRO" -- \
    docker exec meck-pg psql -U meck -d mecklenburg_housing -tAc "$1" 2>/dev/null | tr -d '\r'
}

CURRENT_STAGE="startup"
trap 'log "RESUME_LOAD_FAILED ${CURRENT_STAGE}"' ERR

stage() {
  CURRENT_STAGE="$1"; shift
  log "STAGE_START ${CURRENT_STAGE}"
  "$@" 2>&1 | tee -a "$LOG"
  log "STAGE_END ${CURRENT_STAGE}"
}

log "================================================================"
log "RESUME_LOAD_BEGIN (from pull-cama; staging_parcel already loaded)"
log "staging_parcel present=$(q 'select count(*) from staging_parcel;')"
log "================================================================"

# ---- pull-cama (full county + MasterAddress situs-ZIP enrichment) -------------
stage "pull-cama" "$CLI" pull-cama
log "COUNT staging_cama rows=$(q 'select count(*) from staging_cama;') distinct_pid=$(q 'select count(distinct parcel_id) from staging_cama;') with_situs_zip=$(q 'select count(situs_zip) from staging_cama;')"

# ---- resolve -----------------------------------------------------------------
stage "resolve" "$CLI" resolve
log "COUNT owner total=$(q 'select count(*) from owner;') individual=$(q $'select count(*) from owner where entity_type=\'INDIVIDUAL\';') entity=$(q $'select count(*) from owner where entity_type=\'ENTITY\';')"
log "COUNT owner_parcel edges=$(q 'select count(*) from owner_parcel;')"

# ---- analytics ---------------------------------------------------------------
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

log "RESUME_LOAD_DONE $(ts)"
