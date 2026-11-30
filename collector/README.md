# Common collector – ITS case study, all three teams

Versions: 1.0.3 (28 Nov 2026) harmonics on their own connection (no more 3-s gaps in the 1-second data),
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
| `collector.py` | the recorder |
| `collector.ini` | what is read and how often (change only after the teams agree) |
| `meters.csv` | the five released meters |
| `core_signals.csv` | names of the addresses 1000–1124 |
| `maps/janitza-default_mappings.csv` | the Janitza address list (you copy it here, see step 3) |
| `check_map.py` | compares the Janitza list with the core addresses on one meter |
| `extract.py` | day files → CSV for your team |
| `sciebo_upload.py`, `sciebo.ini.example` | automatic hourly upload |
| `start_collector.bat` | starts the collector and restarts it if it stops |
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
python collector.py --plans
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
Then run `python collector.py --plans` again: the `fast` plan now has fewer extra values.

### 6. Two-minute test (5 min)
```
python collector.py --test 120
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
