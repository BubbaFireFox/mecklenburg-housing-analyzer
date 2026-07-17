#!/usr/bin/env bash
# Stand up the PostGIS container WITHOUT docker compose (this machine has no compose binary).
# Mirrors the `db` service in docker-compose.yml. Idempotent: re-running reuses the volume.
# Run inside the WSL2 distro that has Docker, e.g. from Windows:
#   wsl -d ITSC-3146 -- bash infra/db-up.sh
set -euo pipefail

NAME=meck-pg
IMAGE=postgis/postgis:16-3.4

if docker ps -a --format '{{.Names}}' | grep -qx "$NAME"; then
  echo "container $NAME exists; starting it"
  docker start "$NAME"
else
  echo "creating container $NAME"
  docker run -d --name "$NAME" \
    -e POSTGRES_USER=meck \
    -e POSTGRES_PASSWORD=meck \
    -e POSTGRES_DB=mecklenburg_housing \
    -p 5432:5432 \
    -v meck_pgdata:/var/lib/postgresql/data \
    "$IMAGE"
fi

for i in $(seq 1 60); do
  if docker exec "$NAME" pg_isready -U meck -d mecklenburg_housing >/dev/null 2>&1; then
    echo "postgres ready after ${i}s"
    exit 0
  fi
  sleep 1
done
echo "postgres did not become ready in 60s" >&2
exit 1
