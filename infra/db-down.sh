#!/usr/bin/env bash
# Stop (and optionally remove) the PostGIS container. Data survives in the meck_pgdata volume
# unless you pass --purge. Run inside the WSL2 distro that has Docker:
#   wsl -d ITSC-3146 -- bash infra/db-down.sh          # stop only (data kept)
#   wsl -d ITSC-3146 -- bash infra/db-down.sh --purge  # remove container + volume (data GONE)
set -euo pipefail
NAME=meck-pg
docker stop "$NAME" 2>/dev/null || true
if [[ "${1:-}" == "--purge" ]]; then
  docker rm "$NAME" 2>/dev/null || true
  docker volume rm meck_pgdata 2>/dev/null || true
  echo "removed container and volume (data purged)"
else
  echo "stopped $NAME (data preserved in volume meck_pgdata)"
fi
