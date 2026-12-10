# Common collector – ITS case study, all three teams

Versions: 1.1.0 (3 Dec 2026) live file: data/live/campus_live.db with the last 15 min, written and uploaded to sciebo every 60 s (for the live dashboard; settings live_every_s / live_minutes in sciebo.ini, defaults 60 / 15, 0 = off).
1.0.3 (28 Nov 2026) harmonics on their own connection (no more 3-s gaps in the 1-second data),
harmonic names show the order (u_l1n_h05_v = 5th harmonic of U L1 in V; i_l1_h03_a = 3rd harmonic of I L1 in A;
current harmonics are the odd orders 1-25). extract.py renames the old names (h_u_*, h_i_*) automatically.

One program on the lab PC (F10-HSDT-72, room 2204) reads the five released UMG 800 meters and writes
one database per day. All three teams use the same files, and each team takes out only what it needs
with `extract.py`.

- **Read-only.** Only Modbus function code 3 is sent (`modbus_ro.py`). No setting on a meter is changed.
- **Only the five released meters** (`meters.csv`). Any other address is refused, including 139.6.51.141.
- **Nothing to install.** Plain Python 3.8 or newer. `pymodbus` is not needed.
- **Nothing is deleted early.** 1-second values, 10-second values, harmonics, minute and 10-minute
  averages and the full outage history are all kept. The day files go to sciebo every hour.

## What is recorded

| Plan | Every | Values | Needs the Janitza list |
|---|---|---|---|
| fast | 1 s | addresses 1000–1124: U, I, P, Q, S, cos phi per phase, f, THD-U, THD-I (34 values) | no |
| fast (extra) | 1 s | Janitza values the core does not have, e.g. I4 (neutral), Q1, PF | yes |
| slow | 10 s | THD, TDD, crest factor, PF1, distortion power D, unbalance, energy, min/max memory | yes |
| harmonics | 60 s | voltage and current spectra | yes |
| info | once per connect | meter name, group name | yes |
| agg_1min, agg_10min | 1 min, 10 min | avg / min / max / n of everything (harmonics: 10 min) | – |
| status | when it happens | start, online, offline, refused values, uploads | – |

The other team's lists (FAST, SLOW, HARM in their `config.py`) are copied into `collector.ini`
unchanged, so they lose nothing. Without the Janitza list the collector still runs with the 34 core
values.

Files: one per UTC day, `data/common_YYYY-MM-DD.db` (about 150–250 MB per day for all five meters).
The size will be measured on the first full day.

## Files

| File | What it does |
|---|---|
| `campus_collector.py` | the recorder |
| `collector.ini` | what is read and how often (change only after the teams agree) |
| `meters.csv` | the five released meters |
| `core_signals.csv` | names of the addresses 1000–1124 |
| `maps/janitza-default_mappings.csv` | the Janitza address list (you copy it here, see step 3) |
| `check_map.py` | compares the Janitza list with the core addresses on one meter |
| `extract.py` | day files → CSV for your team |
| `sciebo_upload.py`, `sciebo.ini.example` | automatic hourly upload |
| `start_collector.bat` | starts the collector and restarts it if it stops |
| `install_autostart.bat` | level 1 autostart: start at login of this user (no admin) |
| `install_boot_task.bat` | level 2 autostart: start at Windows start (admin + IT approval) |
| `remove_autostart.bat` | removes both autostarts |
| `check_autostart.bat` / `check_running.py` | shows autostart, whether the collector runs, last status lines (read-only) |
| `switchlog.py` | press a key when you switch a device (labels for NILM) |
| `store.py`, `janitza_map.py`, `modbus_ro.py` | parts used by the programs above |
| `tests/` | tests with a fake meter (for the laptop, needs pytest) |

---

## Lab guide (evening session, about 17:30–22:00)

Open a command window in the folder: in File Explorer click the address bar, type `cmd`, press Enter.
If `python` is not found, use `py` instead in every command.

### 1. Copy and check (10 min)
1. Copy the folder `common-collector` to the lab PC, e.g. `C:\Users\<Campus-ID>\common-collector`.
2. `python --version` → must be 3.8 or newer.

### 2. Tell the other team (5 min)
Their collector stays on tonight. Both run in parallel for one day, so we can compare the data.
Each meter then has two read-only connections, which the UMG 800 can handle.

### 3. Copy the Janitza list (5 min)
Their collector folder on this PC has `maps\janitza-default_mappings.csv`. With their OK, copy
**only this file** into `common-collector\maps\`. Do not copy their `config.py`: it contains 139.6.51.141.
If you don't get the file tonight, go on anyway; the collector then records the 34 core values.

### 4. See what will be read (2 min, no connection to any meter)
```
python campus_collector.py --plans
```
Expected: `Janitza list: … values`, then plans `fast`, `slow`, `harmonics` with numbers of values.
Lines with `nothing in the list matches …` show names the list doesn't have. **Take a photo.**

### 5. Compare the list with the core addresses (2 min, about 20 read requests)
```
python check_map.py --meter R3105
```
For each core address it shows the Janitza value with the same number, or "no match".
It writes `maps\core_equivalents.csv` (afterwards those values are read only once) and
`maps\check_R3105_<time>.csv`. **Take a photo and keep both files.**
Then run `python campus_collector.py --plans` again: the `fast` plan now has fewer extra values.

### 6. Two-minute test (5 min)
```
python campus_collector.py --test 120
```
Expected after the summary: all five meters `online`, `errors 0`. A line `values_refused` is fine:
the meter doesn't have that one value, and it is recorded as empty.

Check the data:
```
python extract.py data --list
python extract.py data --meters R3105 --signals p_l1_w,p_total_w,u_l1n_v --rate raw
```
Open `export\R3105_fast_raw.csv` in Excel: about one row per second, voltage about 230 V,
and power in the kW range (R3105 averaged 3.3 kW in the other team's data).

### 7. sciebo upload (10 min)
1. The account that uploads (ahosen) creates an app password: sciebo → Settings → Security. Target folder: *Power Quality -group 3-2026_27 winter → Lab Data for power quality*.
2. Copy `sciebo.ini.example` to `sciebo.ini` and fill in url, user and app password.
3. `sciebo.ini` stays on the lab PC only. Never put it in a zip, a chat or a repository.

Without `sciebo.ini` the collector still records; the files just stay on the PC.

### 8. Start the recording
Double-click `start_collector.bat`. A window titled *Common collector – do not close* opens.
- Within seconds: one `online` line for each meter.
- Every 60 s a summary with the row counts.
- After 1 minute: `sciebo uploaded common_<date>.db`. Check in the sciebo web page that the file is there.

### 9. Optional, if there is time: switching session for NILM (30–60 min)
The 1-second data from the collector is the measurement; only the switching times are written by hand.
In a second command window:
```
python switchlog.py --on lights
```
Press the key of the device + Enter at the moment you switch it (k = kettle, l = lights,
p = projector, f = fan, c = charger, x = undo last line, q = quit). Switch each device 10 times on and off,
with at least 30 s between switches. The file is `switch_logs\switch_log_<date>.csv`.

### 10. Before you leave (21:45)
1. The collector window shows a recent summary, with all meters `online`.
2. sciebo shows a file updated within the last hour.
3. Lock the PC with **Windows key + L**. **Do not sign out, do not shut down.** Either one stops the recording.
4. Leave the window open. Don't press Ctrl+C.

### What to bring back
- Photos of steps 4, 5 and 6.
- `maps\core_equivalents.csv` and `maps\check_R3105_<time>.csv`.
- `switch_logs\switch_log_<date>.csv`, if you did step 9.

### If something goes wrong

| You see | Meaning / action |
|---|---|
| `STOP: … not one of the five released meters` | someone changed meters.csv; restore the original |
| `already running on this PC` | a second copy was started; close it, one window is enough |
| `offline … timed out` for all meters | the PC lost its network; the collector retries by itself |
| `offline` for one meter only | that meter isn't answering; the collector retries, and the outage is in `status` |
| `upload_failed` | wrong url or password in sciebo.ini; the data stays on the PC and is uploaded later |
| `raw_paused` | less than 5 GB free disk space; the 1-second values pause, everything else goes on |

---

## For the teams: getting your data

Download the `common_*.db` files from sciebo into a folder, e.g. `data`, then run:
```
python extract.py data --list                                              # all names, units, rates
python extract.py data --meters all --signals "u_*n_v,thd_u_*" --rate 10min --stats avg,max   # EN 50160
python extract.py data --meters R3105 --signals "p_*_w,q_*_var" --rate raw --from 2026-12-01 --to 2026-12-07   # NILM
python extract.py data --signals "i_l1_h*" --rate 10min                      # current harmonics L1 (A, odd orders 1-25)
```
Output goes to `export\` with one file per meter (raw data: one per meter and plan), plus `status.csv`
with all outages. Columns `ts_utc` and `ts_local`. Add `--format parquet` for Parquet (needs pandas + pyarrow).

Names follow the same rules as before (`u_l1n_v`, `p_l1_w`, `thd_i_l1_pct`, `energy_wh`, ...). The
Janitza browse path of every value is in `--list` and in the `layouts` table of each day file.

## Rules for all teams
1. One maintainer changes the collector. Changes go in only after the other teams have seen them.
2. Every day file records the collector version and the settings (table `meta`), so each report can cite them.
3. Only the five released meters, read-only. Anything else must be agreed with Thomas Richter first.

## v1.3.0 / v1.3.1 (5 Dec 2026): one collector for all three groups

- Value list merged: the 1-s plan `fast` now holds exactly group 2's 66 values (a superset of our old fast + slow).
  `slow` (10 s) is no longer read. New plan `iharm`: current harmonics every 1 s (52 values, main connection).
  `harmonics`: voltage harmonics every 60 s on the second connection, so nothing waits for its 3-s read.
- New names: `energy_import_wh`, `energy_export_wh`, `energy_apparent_vah`, `energy_reactive_varh`,
  `energy_reactive_ind_varh`, `energy_reactive_cap_varh`, `d_l1_var` … `d_l3_var`.
- Upload: PUT as `<name>.uploading`, then MOVE to `<name>` (a broken upload never replaces a good file).
- `export_group2.py`: writes group 2's `pq_seconds_YYYY-MM-DD.zip` (their CSV files and column names) from a day file.
- Size: about 300 MB per day (estimate; was 155 MB).
- v1.3.1: with `group2_zip = yes` in sciebo.ini, every finished day is also uploaded as group 2's
  `pq_seconds_YYYY-MM-DD.zip` (to `group2_url`, or the same folder). README.txt inside lists completeness per meter.
  A day file is kept on the lab PC until that zip is confirmed in sciebo. Export streams (about 25 MB memory).
- v1.3.2: `campus_live.db` gets a `freshness` table (per meter: newest reading, age in s, online) and leaves out the
  1-s current harmonics (kept small: about 1.7 MB). New `campus_history.db.gz`: last 7 days of 10-min values
  (`agg_10min`, and `harm_10min` with one JSON list per spectrum), hourly, about 12-15 MB, for anyone without DuckDB.
  `group2_hourly = yes` also uploads group 2's zip of today every hour ("day so far").

## v1.4.0 (7 Dec 2026): the common collector for all three groups (Group 1, Group 2, Group 3)

Taken from group 2's collector (1s-1.8, config.py / collector.py / snapshot.py):
- the same 66 values every 1 s, current harmonics every 1 s, voltage harmonics every 60 s (since v1.3.0)
- their daily zip `pq_seconds_YYYY-MM-DD.zip`, hourly "day so far" and complete after the day (since v1.3.1)
- their dashboard files `live.db.gz` (every 60 s, was 2 min) and `history.db.gz` (hourly), same tables
  and names (`group2_snapshot.py`, `group2_snapshot = yes`)
- upload under a temporary name, then rename (since v1.3.0); meter IP addresses removed from all files
  that leave the PC; a `missed` status line for every read that ran late; reconnect after 1, 2, 4, 5, 5 … s
New for everyone: `campus_live_1min.csv` every minute next to `campus_live.db` (1-minute averages of the last 60 min,
one row per meter and minute: opens in Excel, no code needed).
Kept from ours: no extra packages (no pymodbus: our own client can only send function code 03),
one SQLite day file with 1-/10-min averages, `campus_live.db` with every 1-s reading of the last 15 min,
the five released meters only (UMG 2.215 / 139.6.51.141 is refused), 51 automated tests.

Files in sciebo with `group2_zip = yes`, `group2_hourly = yes`, `group2_snapshot = yes`:

| Folder | File | Every |
|---|---|---|
| ours (`url`) | `campus_live.db` | 60 s |
| ours | `common_YYYY-MM-DD.db` | 60 min (today so far), complete after the day |
| ours | `campus_history.db.gz` | 60 min |
| group 2 (`group2_url`) | `live.db.gz` | 60 s |
| group 2 | `history.db.gz` | 60 min |
| group 2 | `pq_seconds_YYYY-MM-DD.zip` | 60 min (today so far), complete after the day |

## v1.4.1 (7 Dec 2026): collector and snapshot as two parts, like group 2

| Part | File | Makes | Every |
|---|---|---|---|
| collector | `collector.py` | day file `common_YYYY-MM-DD.db` (all readings); group 2's `pq_seconds_YYYY-MM-DD.zip` | upload hourly |
| snapshot | `campus_snapshot.py` | `campus_live.db`, `campus_live_1min.csv` (live data); `campus_history.db.gz` (trends); group 2's `live.db.gz`, `history.db.gz` | 1 min / 60 min |

- Normally the collector runs the snapshot part itself: one program to start, one window.
- Like group 2: `py collector.py --no-snapshots` plus `py snapshot.py` in a second window.
- `py campus_snapshot.py --once`: make and upload every snapshot file now (a test, or after filling a gap).
- Group 2's `snapshot_info` now has both `live_minutes` and `history_days`, as in theirs.
- Alarm when data stops coming: `node-red/` (Node-RED flow + Telegram bot) or `tools/watch_data.py`.

## v1.4.2 (7 Dec 2026): our own file names

Our files have names of their own, so nobody mixes them up with group 2's:

| Ours (new name) | Was | Group 2's (unchanged, in their folder) |
|---|---|---|
| `campus_collector.py` | `collector.py` | `collector.py` |
| `campus_snapshot.py` | `snapshot.py` | `snapshot.py` |
| `campus_live.db` | `live.db` | `live.db.gz` |
| `campus_live_1min.csv` | `live_1min.csv` | - |
| `campus_history.db.gz` | `history.db.gz` | `history.db.gz` |
| `common_YYYY-MM-DD.db` (unchanged) | | `pq_seconds_YYYY-MM-DD.zip` |

- `collector.ini` `[collector] snapshots = inside` (default: one window) or `separate`
  (then also start `start_snapshot.bat`).
- After unzipping over an older version, delete the old `collector.py` and `snapshot.py` in the folder.

## v1.5.0 (7 Dec 2026): everything into our sciebo folder

All files go into one folder (ours). Nothing is written to Group 2's folder any more; Group 2 reads ours.

| File | Every | What |
|---|---|---|
| `common_YYYY-MM-DD.db` | 60 min (today so far), final after the UTC day | full data, SQLite |
| `campus_day_YYYY-MM-DD.zip` | 60 min (today so far), final after the UTC day | the same day as CSV: one file per meter and rate, README with completeness |
| `campus_live.db` | 60 s | last 15 min of 1-s readings, `latest`, `meters_now` (newest reading and online per meter) |
| `campus_live_1min.csv` | 60 s | 1-min averages of the last 60 min |
| `campus_history.db.gz` | 60 min | 10-min values and harmonic spectra, last 7 days |

- New `day_zip.py` (also by hand: `py day_zip.py data\common_2026-12-08.db`). Settings `day_zip`, `day_zip_hourly`.
- Removed: `group2_snapshot.py`, `export_group2.py`, `maps/group2_columns.csv`, the `group2_*` settings.
- `campus_live.db`: table `freshness` renamed `meters_now`.
- `meters.csv` lists UMG 2.215 switched off (enabled = 0) for later. It stays refused until it is released in
  writing and added to `RELEASED` in `modbus_ro.py`.
- Ideas taken over from Group 2's collector (credit them in the report): every value every second,
  current harmonics every second, upload under a temporary name, completeness in a README per day.

## v1.5.1 (7 Dec 2026): Berlin time without tzdata

- Windows Python has no time-zone table without the extra package `tzdata`: `campus_live_1min.csv` failed
  with `ZoneInfoNotFoundError` on the lab PC. New `berlin_time.py` uses the table if present, else the EU
  summer-time rule (tested against the table for every half hour of 2026-2027).

## v1.5.2 (7 Dec 2026): alarm without a laptop (Healthchecks.io)

- New `heartbeat.py`. After every successful live upload (`campus_live.db` + `campus_live_1min.csv` on sciebo)
  the collector sends a short "alive" signal to Healthchecks.io; a second signal only when every enabled meter
  delivered in the last 30 s (otherwise a `/log` line naming the offline meters). If signals stop for longer
  than the grace time, Healthchecks.io sends the alarm to the Telegram group. Works with the laptop off.
- Settings: `[healthcheck] alive_url`, `meters_url` in `sciebo.ini` (lab PC only). Empty = off.
- Test without restarting the collector: `py heartbeat.py --test`.
- Sent: the signal and one text line ("5/5 meters online"). No measurement data, IP addresses or passwords.
  A failing signal is logged once (`ping_failed`) and never stops recording.

## v1.5.3 (7 Dec 2026): no -wal/-shm files in sciebo

- The hourly and final copies of the day file are uploaded in SQLite rollback mode (`journal_mode=DELETE`)
  instead of WAL. Before, every reader on a laptop created `common_….db-wal` / `.db-shm` next to the synced
  file, and the sciebo desktop client uploaded them into the shared folder. Day files uploaded before v1.5.3
  stay in WAL mode; read them from a copy, or delete stray -wal/-shm files in sciebo.

## import_group2.py (10 Dec 2026): fill 4-6 Dec with group 2's recording
- Converts group 2's `pq_seconds_YYYY-MM-DD.zip` into our `common_YYYY-MM-DD.db` + `campus_day_YYYY-MM-DD.zip`.
- Matched by register address (both collectors read the same 310 registers); values and averages identical
  to group 2's CSV (checked). Source written into meta, status ("imported") and the zip README.
- `python collector/import_group2.py <zips> --template <one of our v1.5 day files> --out <folder>`
- day_zip.py: README shows a SOURCE line when the day file's meta has one.
