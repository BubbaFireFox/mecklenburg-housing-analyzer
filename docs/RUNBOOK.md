# RUNBOOK — end-to-end pipeline on live data

Reproducible steps to stand up Postgres + PostGIS, run the ingest→resolve→analytics pipeline
against the live county services, and serve the masked API. Updated by infra from a re-run on
2026-07-15 (Windows 10, no Docker Desktop) that VERIFIED the 8 backend bug fixes on real data.

> **What changed since the first run:** the 8 bugs are now FIXED IN SOURCE. Two manual
> workarounds the old runbook required are GONE:
> - **BUG #2** — `staging_parcel.geom` is now `nullable=True` in the model. The one-time
>   `ALTER TABLE ... DROP NOT NULL` after `init-db` is NO LONGER needed.
> - **BUG #8** — the CLI/app now call `load_dotenv()` at startup. `MECK_DATABASE_URL` is read
>   from `.env` automatically; you no longer have to export it or inline-prefix every command.
>   (You still MAY export it; a real env var overrides `.env`.)

## Environment on THIS machine (important context)

- **Windows 10 Home 19045**. **No Docker Desktop, no local Postgres, no psql.**
- Docker IS available inside a **WSL2 Ubuntu distro named `ITSC-3146`** (the logged-in user is
  in the `docker` group; the engine runs there).
- WSL is configured `networkingMode=mirrored`, but that mode is **not supported** on this
  Windows build — WSL silently falls back to **NAT**. Under NAT, WSL2 still forwards published
  container ports to Windows `localhost`, so `127.0.0.1:5432` reaches the container. (Verified.)
- The Python project (`.venv` / uv) runs on the **Windows** side and connects to the DB over
  `localhost`. Postgres runs in the WSL Docker container.

### Two gotchas the runbook accounts for

1. **Keep WSL alive.** An ephemeral `wsl -d ITSC-3146 -- <cmd>` invocation lets WSL tear the
   distro down when idle, which **kills the Postgres container** (observed twice: the container
   was reaped ~20 min after the first run ended). Hold a long-lived WSL session open for the
   duration of the work:
   ```bash
   # Windows shell — leave this running (or run it detached) while you use the DB:
   wsl -d ITSC-3146 -- bash -lc "echo keepalive; sleep 100000"
   ```
2. **Path translation in Git Bash.** When invoking WSL scripts by their `/mnt/c/...` path from a
   Git Bash shell, prefix with `MSYS_NO_PATHCONV=1` or Git Bash rewrites `/mnt/c/...` into a
   Windows path and the script isn't found. The pattern used below:
   ```bash
   MSYS_NO_PATHCONV=1 wsl -d ITSC-3146 -- bash -lc 'cd /mnt/c/.../mecklenburg-housing-analyzer && bash infra/db-up.sh'
   ```

## 1. Stand up Postgres + PostGIS

Canonical definition: `docker-compose.yml` (service `db`, image `postgis/postgis:16-3.4`).
On a host WITH Docker Compose v2: `docker compose up -d`.

On THIS machine (no compose binary), use the `docker run` wrapper. For a FRESH rebuild
(drop/recreate so stale data can't mask a fix), purge first:
```bash
MSYS_NO_PATHCONV=1 wsl -d ITSC-3146 -- bash -lc \
  'cd /mnt/c/Users/kirkp/Desktop/second-brain/10-Projects/mecklenburg-housing-analyzer && \
   bash infra/db-down.sh --purge && bash infra/db-up.sh'
```
`db-up.sh` creates container `meck-pg` (user `meck` / pw `meck` / db `mecklenburg_housing`) on
`5432`, with named volume `meck_pgdata`, and waits for readiness.

Verify from Windows:
```bash
powershell -NoProfile -Command "Test-NetConnection 127.0.0.1 -Port 5432 -InformationLevel Quiet"   # -> True
```

Tear down (data preserved) / purge (data deleted):
```bash
MSYS_NO_PATHCONV=1 wsl -d ITSC-3146 -- bash -lc 'cd /mnt/c/.../mecklenburg-housing-analyzer && bash infra/db-down.sh'           # stop, keep volume
MSYS_NO_PATHCONV=1 wsl -d ITSC-3146 -- bash -lc 'cd /mnt/c/.../mecklenburg-housing-analyzer && bash infra/db-down.sh --purge'   # remove container + volume
```

## 2. Configure and install the Python project

```bash
cd C:/Users/kirkp/Desktop/second-brain/10-Projects/mecklenburg-housing-analyzer
# .env already written by infra; MECK_DATABASE_URL points at 127.0.0.1:5432
uv sync                   # reuses the existing .venv; source is editable-installed
```
`.env` DB URL: `postgresql+psycopg://meck:meck@127.0.0.1:5432/mecklenburg_housing`

**BUG #8 (fixed):** you do NOT need to export `MECK_DATABASE_URL` — the CLI/app auto-load `.env`
from the current working directory via `load_dotenv()`. Run every command below from the project
root. A real exported env var still wins over `.env`.

## 3. init-db

```bash
.venv/Scripts/meck-housing.exe init-db
```
Enables PostGIS and creates all staging + derived tables. **No manual ALTER needed anymore**
(BUG #2 fixed: `staging_parcel.geom` is nullable in the model; `staging_cama` uses a surrogate
`id` PK with a NON-unique `parcel_id` index, per BUG #3).

## 4. Pull live data

### Full county pull (production shape)

```bash
.venv/Scripts/meck-housing.exe pull-polaris   # ~396k geometries (throttled) -> staging_parcel
.venv/Scripts/meck-housing.exe pull-cama      # ~428k CAMA rows + MasterAddress situs-ZIP -> staging_cama
```
The CLI commands pull the FULL county (`where=1=1`, no bbox). With BUGS #1/#3/#4 fixed they no
longer crash on multi-ring geometry or condo dup-PIDs, and `pull-cama` auto-enriches situs ZIP
from the MasterAddress service. On THIS dev machine a full pull is HOURS-scale (396k polygons +
428k CAMA + 674k address rows at a polite throttle), so it was not run unbounded here.

### Bounded verification pull (what was actually run) — `infra/verify_pull.py`

`infra/verify_pull.py` bounds BOTH services (POLARIS + CAMA + MasterAddress) to ONE shared bbox
so the PID join, map layer, and ZIP trends overlap. **It deliberately does NOT carry the old
BUG #1/#3 workarounds** — it uses the REAL, unmodified source `_to_parcel` and `load_cama` so it
actually EXERCISES the source fixes (if a fix regressed, this harness crashes exactly where the
unbounded CLI would). It does not modify application source.

```bash
# Larger box than the first run. ~32k parcels / ~43k CAMA / ~90k addresses; ~9 min end-to-end.
VERIFY_BBOX="-80.86,35.18,-80.78,35.26" .venv/Scripts/python.exe infra/verify_pull.py
# -> VERIFY_DONE parcels=32442 cama=43348
```
Env knobs: `VERIFY_BBOX="minx,miny,maxx,maxy"` (default a large central-Charlotte box),
`VERIFY_HARD_CAP` (safety net, default 200000).

> The older `infra/sample_pull.py` is retained but SUPERSEDED for verification: it carries the
> pre-fix workarounds and would mask a regressed source. Use `verify_pull.py` to test fixes.

## 5. resolve → analytics

```bash
.venv/Scripts/meck-housing.exe resolve     # -> owner + owner_parcel edges
.venv/Scripts/meck-housing.exe analytics   # -> multi_home / recent_mover / trend_bucket
```

## 6. serve

```bash
.venv/Scripts/meck-housing.exe serve --host 127.0.0.1 --port 8000
```
Smoke the endpoints (all masked aggregates; only `/reveal` returns one full name):
```bash
curl http://127.0.0.1:8000/api/health
curl "http://127.0.0.1:8000/api/trends"
curl "http://127.0.0.1:8000/api/owners/multi?limit=3"
curl "http://127.0.0.1:8000/api/owners/movers?limit=3"
curl "http://127.0.0.1:8000/api/parcels/geo?bbox=-80.86,35.18,-80.78,35.26&limit=500"
# ownerId is a 32-char hex hash (BUG #6); echo it back to reveal exactly one name:
curl -X POST "http://127.0.0.1:8000/api/owners/<ownerIdHash>/reveal"
```

## 7. Frontend (live cross-origin — BUG #7 fixed)

`frontend/.env.local` points at the live API (`NEXT_PUBLIC_API_BASE=http://localhost:8000`,
`NEXT_PUBLIC_USE_MOCKS=false`).
```bash
cd frontend && npm install && npm run dev   # http://localhost:3000 (redirects to /map)
```
**CORS now works (BUG #7):** the FastAPI app enables `CORSMiddleware` from `config.cors`
(non-wildcard allow-list; `http://localhost:3000` in dev). Verified: preflight OPTIONS and GETs
from Origin `http://localhost:3000` return `access-control-allow-origin: http://localhost:3000`;
a disallowed origin gets NO allow-origin header. The dashboard loads real data cross-origin.

## Observed results from the VERIFY re-run (bounded, bbox -80.86,35.18,-80.78,35.26)

| stage | count |
|---|---|
| staging_parcel | 32,442 (32,427 with geometry; **15 degraded to NULL** by bad multi-ring geometry — BUG #1) |
| staging_cama | 43,348 rows across 32,370 distinct PIDs; **643 PIDs carry >1 owner row** (condos preserved — BUG #3) |
| CAMA rows with situs_zip (MasterAddress join) | 31,528 across 12 ZIPs (BUG #4) |
| owner (derived) | 36,411 (30,148 INDIVIDUAL / 6,263 ENTITY) |
| owner_parcel edges | 43,851 |
| multi_home_flag | 616 (tier "2": 479, "3-5": 112, "6+": 25) |
| recent_mover_flag | 30,413 rows; 6,507 recent |
| trend_bucket | **5,473** (2,622 at sampleSize>=5; grouped by SITUS ZIP — BUG #4) |

Bug-fix verification (all PASS): geometry pull completed without aborting (BUG #1); condo dup PIDs
preserved without UniqueViolation (BUG #3); `/api/trends` returns 2,622 ZIP buckets (BUG #4);
government/company owners classify ENTITY and don't leak into `/multi` (BUG #5); every `ownerId`
is a 32-hex hash with no raw `NAME|ADDRESS` fingerprint in any payload/log, reveal round-trips on
the hash (BUG #6); CORS headers present for the frontend origin (BUG #7); `.env` auto-loaded
(BUG #8). Masking ON by default; single-row reveal returns one name; unknown ownerId → 404;
malformed bbox → 400; list routes ignore `reveal`/`unmask` and stay masked; geo features carry
flags only.

## Teardown

```bash
# stop the frontend dev server and the API (Ctrl-C, or kill the background tasks)
# stop the DB but KEEP data:
MSYS_NO_PATHCONV=1 wsl -d ITSC-3146 -- bash -lc 'cd /mnt/c/Users/kirkp/Desktop/second-brain/10-Projects/mecklenburg-housing-analyzer && bash infra/db-down.sh'
# OR purge everything (container + volume):
MSYS_NO_PATHCONV=1 wsl -d ITSC-3146 -- bash -lc 'cd /mnt/c/Users/kirkp/Desktop/second-brain/10-Projects/mecklenburg-housing-analyzer && bash infra/db-down.sh --purge'
# then release the keepalive WSL session (Ctrl-C it), and optionally: wsl -d ITSC-3146 --shutdown
```
