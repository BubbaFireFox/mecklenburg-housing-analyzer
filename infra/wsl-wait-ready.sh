#!/usr/bin/env bash
# Waits for the meck-pg PostGIS container to accept connections, then prints version + PostGIS.
set -euo pipefail
for i in $(seq 1 60); do
  if docker exec meck-pg pg_isready -U meck -d mecklenburg_housing >/dev/null 2>&1; then
    echo "READY_AFTER_${i}s"
    break
  fi
  sleep 1
done
docker exec meck-pg psql -U meck -d mecklenburg_housing -tAc "select version();"
docker exec meck-pg psql -U meck -d mecklenburg_housing -tAc "create extension if not exists postgis; select postgis_full_version();"
