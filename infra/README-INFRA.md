# infra/ — deployment & DB standup

Infra artifacts for running the analyzer locally against live data. None of these edit
application source (`src/`); they stand up the database, bound a real-data pull, and document
the run. See `../docs/RUNBOOK.md` for the full end-to-end procedure.

## Files

| file | what it is | costs money? | third party? |
|---|---|---|---|
| `../docker-compose.yml` | canonical PostGIS service (`postgis/postgis:16-3.4`). Use on any host with Compose v2. | no | Docker Hub image only |
| `db-up.sh` | compose-less `docker run` that mirrors the compose service. Used on THIS machine (no compose binary). Idempotent; waits for readiness. | no | — |
| `db-down.sh` | stop the container (data kept) or `--purge` (remove container + volume). | no | — |
| `wsl-wait-ready.sh` | wait for readiness + print PG/PostGIS versions. | no | — |
| `sample_pull.py` | **infra harness** for a BOUNDED real-data pull. Reuses the real client + loader code, restricts both county services to one shared bbox, and carries the three bug workarounds so the pull completes. Not application code — a driver that calls the app's public functions. | no | live county ArcGIS services (POLARIS, meckgis) |
| `counts.sql` | quick staging-count sanity queries. | no | — |

## Runtime shape on this machine

- Postgres + PostGIS: Docker container `meck-pg` inside WSL2 distro `ITSC-3146`.
- Python pipeline + API: Windows-side `.venv` (uv), connects over `127.0.0.1:5432`.
- Data volume: `meck_pgdata` (Docker named volume, survives container restarts).

## What is automated vs manual

- **Automated:** DB standup (`db-up.sh`), readiness wait, bounded pull, resolve/analytics/serve
  via the existing CLI.
- **Manual (per the RUNBOOK):** keep a WSL session alive so the container isn't reaped;
  set `MECK_DATABASE_URL` in the env (the app does not load `.env`); apply the one-time
  `staging_parcel.geom DROP NOT NULL` fix until BUG #2 is fixed in source.

## Cost / third-party summary (mission)

- No paid SaaS, no analytics, no trackers. One public Docker image, one local DB.
- Live network egress touches only the two Mecklenburg County ArcGIS services, with an honest
  self-identifying User-Agent and a request throttle — the sanctioned, respectful path.
- Owner names are stored in full (public record) but the API masks by default and the only
  unmask path is single-row reveal. Verified in the run.
