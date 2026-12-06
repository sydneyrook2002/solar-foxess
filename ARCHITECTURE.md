# Architecture

Read this first. It says where things live, which way imports may point, and how data and FoxESS calls flow.

## Layers (imports only point down)

```
routes/            thin HTTP handlers, one APIRouter per area; parse, call a service, return
schemas.py         request bodies (Pydantic)
*_service.py       build the payloads: overview, history, weather, compare, benchmark, cleaning, diagnostics, orientation
solar_model/       the solar model: pure functions (no database, no FoxESS, no HTTP)
                   healthy.py (physics reference for a healthy plant), geometry.py (sun position, tilted sunlight, glass reflection), bifacial.py (assumed rear gain),
                   orientation.py + profile.py (roof-angle fit, hour-by-hour profile), yield_by_angle.py (best roof direction)
diagnostics/       side-by-side diagnostics statistics: pure functions
cache.py           memory cache, stale-while-revalidate, the activity-gated warmer
foxess_gateway.py  the one door to FoxESS (log, count, policy)      foxess_client.py  signing, rate limit, endpoints
weather_client.py  hourly sunlight from Open-Meteo: day cache, back-off    weather_http.py   every weather request + its log
weather_places.py  place to coordinates                                    weather_satellite.py  NASA POWER / model checks
storage/           database access, one module per job (below); local_first.py  SQLite primary, background sync to Neon
accounts_store.py, auth.py, usage.py, sun.py, windows.py, config.py   small shared helpers
server.py          builds `app`: middleware, CORS, routers, hooks, SPA mount (kept last)
analytics.py       facade re-exporting solar_model/ and diagnostics/ under the old import path
```

`server:app` is the entry point (uvicorn, Render, `scripts/e2e_check.py`). Route registration order matters only for the SPA catch-all, which must stay last.

## Where to find things

| I want to change... | Look in |
|---|---|
| an endpoint's parameters or response wiring | `routes/<area>.py` |
| what an endpoint computes | the matching `*_service.py` |
| the expected-output baseline (PR), site tilt/facing, sunlight fit, wash analysis, clear-day curve | `solar_model/` |
| diagnostics statistics and likely causes | `diagnostics/` |
| when FoxESS may be called | `foxess_gateway.py` (`allow_live`) and `history_service.py` (finished days) |
| cache lifetimes, the warmer | `cache.py`, `config.py` |
| sign-in, sessions, vault | `auth.py`, `routes/auth.py` |
| what is stored, schema | `storage/` (`engine` connection, `schema`, `accounts`, `settings`, `cache_store`, `usage_store`, ...) |
| whether a saved copy of FoxESS data is still good | `history_service.copy_is_good` / `stored_copy` |

## FoxESS calls: one door, with a reason

Everything asks `foxess(account)` for a connection. Each call goes through `_observe`, which logs one line (`foxess op=... plant=... purpose=... reason=... ms=... ok=...`), counts it, and feeds `recent_calls` and any `add_call_listener` subscriber.

- **purpose** says what the call is for: `today-live`, `past-day`, `metadata`.
- **reason** says who caused it: `user:<route>` (ids collapsed to `{id}`) or `warmer`. The middleware sets it per request; the warmer sets it per pass.
- **policy**: live reads for today run only while the inverter is online (`allow_live`); otherwise a skip is recorded and nothing is called. Finished days are read from the database and never fetched again (a day is final when its sun window plus 1.5 h has passed, `sun.solar_day_final`).

## Usage and database observability

`usage.py` aggregates in memory and flushes every 60 s to the `usage_log` table, keyed by day, source, plant, reason and detail (calls, skipped, queries, ms, slowest). `GET /api/usage` returns by-reason tables, database cost per screen, quota against 1,440 calls per key per day, warnings and sync status; `GET /api/usage/recent` lists the newest calls and skips. The Settings page shows the same. Each API response carries `X-DB-Queries`, `X-DB-Ms`, `X-DB-Top` and `X-Total-Ms`.

## Local-first storage

When `DATABASE_URL` is set, requests are served from `data/solar.db` (SQLite). Writes also go to an outbox that a background worker replays to Neon; `local_first.py` translates the SQL. On a fresh start (new deploy, empty file) it pulls the tables from Neon first. Local schema set-up and seed writes are discarded from the outbox so they never reach Neon. Shutdown flushes what is left. Without `DATABASE_URL` the app is plain SQLite. `SOLAR_LOCAL_FIRST=0` turns it off.

## Reading data: memory, then database, then FoxESS

1. memory (`cache.get_cached` / `swr`)
2. database copy (`cache.cached_foxess_read`, history days, snapshots)
3. FoxESS, only where the policy above allows, then saved back to the database

The warmer refreshes registered `swr` entries only while someone has used the app recently, never when nobody is there.

## Rules for the solar model

`solar_model/` and `diagnostics/` take data in and return numbers; they import nothing from storage, FoxESS or HTTP. Model changes (a measured fleet reference instead of the fixed `EXPECTED_PR_FACTOR`, sky-index or temperature correction) are edits in that folder with unit tests, without touching routes. Shade is not cloud; idle after sunset is not offline.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

- Importing `server` loads `.env` (the real database), so test modules pop `DATABASE_URL` and run against a temporary SQLite file for anything that can save (the warmer and usage counters save too).
- Connection state is read in `storage.engine`, so patch it there: `patch.object(engine, "SQLITE_PATH", ...)`, `DATA_DIR`, `_schema_ready`, `load_project_env`, `_open_postgres`, `_outbox_ready`.
- Patch a name in the module that owns it (`cache`, `sun`, `auth`, `history_service`, `overview_service`, `cleaning_service`, `routes.accounts`), not in `server`.
- Weather requests go through `weather_http.get_json`; patch that. Backoff and the memory cache (`_backoff_until`, `_wx_cache`) live in `weather_client`.
- A quick check that no test touches the real file: note `data/solar.db`'s modified time, run the suite, compare.

## Saved copies: one rule

`history_service.copy_is_good(hit, final_at, fresh_for)` decides whether a saved copy may stand in for a FoxESS call: saved after the thing stopped changing, or (for something still running) saved less than `fresh_for` seconds ago. `stored_copy` is the database-first read built on it, and skips the database when nothing can be good yet. Day readings, reports, fault history and monthly kWh all use it.

## Known open items

- None structural. Possible later work: the sunlight model improvements (measured fleet reference instead of the fixed `EXPECTED_PR_FACTOR`, sky-index and temperature correction), which live in `solar_model/`.
