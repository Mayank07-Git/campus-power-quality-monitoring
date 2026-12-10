# Dashboard – Campus Power Monitor

Python Dash app in the look of our 6 Nov 2026 dashboard design. It reads the DuckDB file written by
the analysis package (`analysis/ingest/ingest.py`) and never talks to the meters or the lab PC.

## Run (laptop, WSL or Windows)
```
pip install -r dashboard/requirements.txt
python dashboard/app.py --db ~/ITS_analysis_package/its.duckdb --analysis ~/ITS_analysis_package
```
Open http://127.0.0.1:8050 in the browser. Ctrl+C stops it.
- `--db`: the DuckDB file (`its.duckdb`).
- `--analysis`: the folder of the analysis package. It's needed for the EN 50160 table and the health tables (Admin page).
- New data appears after `update.sh` / `update.bat` has loaded the newest sciebo files. The dashboard refreshes every 2 minutes.
  The data is up to about 60 minutes behind the meters, because the collector uploads hourly.

## Live view (collector v1.1.0+)
The collector uploads `campus_live.db` (the last 15 min of all readings) every minute into the same sciebo folder.
`live.py` / `app.py --live` read it every 30 s. The header shows `● Live · hh:mm:ss`; "now" values (mean of the last 60 s),
today's curve, the meter cards and the 1-s charts are then **about 1–2 minutes behind the meters**. Everything older
comes from DuckDB. Without a fresh campus_live.db (older than 5 min), the dashboard falls back to the hourly data and says so.
campus_live.db needs the **sciebo desktop client**: `sciebo_sync.py` downloads only the day files.

## Live mode: everything automatic (recommended)
```
./dashboard/live.sh
```
- **Every 5 minutes** it loads new or changed day files from the synced sciebo folder into DuckDB (`analysis/ingest/ingest.py`; unchanged files are skipped).
- After each load it clears the dashboard's cache. The open page refreshes every minute.
- The dashboard runs in the same process: open http://127.0.0.1:8050. Ctrl+C stops both.
- While a load runs (a few seconds per hour), the dashboard keeps showing the last result.
- Log: `dashboard/live.log`.
- Without the sciebo desktop client: add `--sync-ini sciebo_sync.ini` (in `live.sh`). Then it downloads with the analysis package's `sciebo_sync.py` and your own app password.

**Delay meter → screen** = lab-PC upload interval (`upload_every_min`, now 60 min) + sciebo sync (seconds) + check interval (5 min).
With `upload_every_min = 15` on the lab PC, it's about 15–20 minutes.

## Screens (v0.3)

| Screen | Content |
|---|---|
| Overview | Power now, energy today, peak, night base load, 1-s completeness, voltage range; today vs same day last week (or yesterday); one card per meter with a 24 h sparkline; data health; alerts and maintenance hints (placeholders until those parts exist) |
| Meter detail | Meter / time range / value group; 1-s values for up to 6 h, 1-min or 10-min means beyond that; table per phase; this week vs last week; voltage harmonics vs EN 50160 limits; current harmonics |
| Power quality and energy | EN 50160 weekly verdict per meter (95th percentile vs limit), voltage events, energy per day, heat map hour × day |
| NILM lab | 1-s P/Q of R3105 (starting point; event detection is next) |
| Forecast | Data available so far (the model follows) |
| Admin | Loaded day files, completeness per day/meter/plan, outages, collector status log |

There's an EN / DE switch at the top right; the choice is remembered in the browser.

## Files
- `app.py`: layout, pages, charts
- `data.py`: read-only DuckDB queries (short connections, so `update.sh` is never blocked)
- `i18n.py`: English/German texts
- `assets/style.css`: colours, fonts and cards from the design

## Local mirror (since 7 Dec 2026)
`live.py` never opens a database inside the synced sciebo folder. Every round it copies new or changed
`common_*.db` files to `~/its_mirror` (option `--mirror`) and the ingest reads only that folder. Reason: SQLite
creates `name.db-wal` / `name.db-shm` next to a file it opens, and the sciebo client uploads them into the shared
folder. The live file is also read from a temporary copy. `--mirror off` restores the old behaviour.
The mirror needs about as much disk as the day files (~300 MB per day).

## Accounts and roles (stage 1 platform, 11 Dec 2026)
- `python dashboard/users.py add <name> --role admin|team|professor|staff|guest` creates `dashboard/users.json`
  (password hashes only; never commit it). `list`, `passwd`, `remove` as well.
- Start with accounts: `python dashboard/live.py ... --users dashboard/users.json`. Without `--users` the dashboard
  only serves this laptop (127.0.0.1) and refuses `--host 0.0.0.0`.
- Roles: admin/team = everything; professor = everything except Admin; staff (IT, electricians) = Status,
  Overview, Meter detail, Power quality, Reports & files; guest (other groups) = the same without NILM/Forecast/Admin.
  Full `.db` day files only for admin, team, professor.
- New pages: **Status** (phone view), **Reports & files** (EN 50160 week as HTML/PDF and CSV, READ_ME_FIRST guide,
  day zips, live CSV). Downloads only come from the synced sciebo folder and only by fixed name patterns.
- EN 50160 table: U 100 % now shows the lowest–highest 10-min mean of the week (limits 195.5–253 V).
- Docker: see ../docs/DOCKER.md.
