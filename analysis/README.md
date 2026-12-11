# ITS Case Study 1 – analysis package

This package loads the common collector's day files into a DuckDB database. It then writes a data health report and the weekly EN 50160 tables.

Version 0.3, 28 Nov 2026. It was tested on the real day file `common_2026-11-28.db` and on synthetic files.

The package only **reads** the day files from the sciebo-synced folder. It never connects to the meters or the lab PC. With the recommended setup (sciebo desktop client) it needs no password. The optional WebDAV download (section 1b) uses your own sciebo app password, kept only on your laptop.

## What's in the folder

| Path | What it is |
|---|---|
| `update.bat` | Runs all three steps below in one go (double-click it after the one-time setup) |
| `ingest\ingest.py` | Loads new or changed day files `common_YYYY-MM-DD.db` into `its.duckdb` |
| `ingest\sciebo_sync.py` | Optional: downloads new or changed day files from sciebo over WebDAV, without the desktop client (section 1b) |
| `sciebo_sync.ini.example` | Template for your own `sciebo_sync.ini` (only for section 1b) |
| `.gitignore` | Keeps `sciebo_sync.ini`, the database and the results out of git |
| `ingest\health_report.py` | Data health report as HTML + CSV: completeness, gaps, outages |
| `en50160\run_en50160.py` | Weekly EN 50160 tables as CSV |
| `en50160\en50160_weekly.py` | The EN 50160 rules as code, also importable from Python or the dashboard |
| `en50160\EN50160_evaluation_rules_v0.2.md` | The rules, limits and decisions behind them |
| `tests\` | Synthetic tests. `collector_v1.0.3\` holds copies of the collector's `store.py`, `janitza_map.py` and `extract.py`, used only by the test |
| `examples\` | Two finished health reports: the real 28 Nov and the synthetic test |
| `requirements-lock.txt` | **Exact** package versions the whole team installs |
| `requirements.txt` | Minimum package versions (fallback only, see section 1) |

Not included: no day files, no `sciebo.ini` or `sciebo_sync.ini`, no passwords.

## 0. Getting the package

The package is the `analysis\` folder of the team repository [campus-power-quality-monitoring](https://github.com/Mayank07-Git/campus-power-quality-monitoring). The repository is private; ask Mayank for access. Clone it to **your own laptop**, outside the sciebo folder:

```
cd C:\Users\<you>
git clone https://github.com/Mayank07-Git/campus-power-quality-monitoring.git
cd campus-power-quality-monitoring\analysis
```

**Every command in this README runs inside the `analysis\` folder.** Get updates later with `git pull`. If a pull changes `requirements-lock.txt`, run the `pip install -r requirements-lock.txt` line from section 1 again.

**Never commit or share these.** The `.gitignore` files already keep them out of git, and each person makes their own:

- `.venv\` (your Python environment, which only works on the laptop that created it)
- `its.duckdb`, `health\`, `en50160_out\`, `update.log` (your local data and results)
- `sciebo_sync.ini` (your password)

## 1. One-time setup (Windows)

The whole team uses the **same Python version and the same package versions**, each in its own virtual environment (`.venv`) inside the package folder. That way the package never mixes with other Python projects on your laptop. For example, if `py` already points to a venv from another course, that venv won't have duckdb.

1. **Python 3.13.** Install it from python.org with "py launcher" ticked. Check it with:
   ```
   py -3.13 --version
   ```
2. **Open a cmd window in the `analysis` folder:** click the Explorer address bar, type `cmd` and press Enter. Use **cmd**, not PowerShell, for every command in this README.
3. **Create the venv and install the exact versions:**
   ```
   py -3.13 -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements-lock.txt
   ```
4. **Activate the venv.** Do this every time you open a new cmd window:
   ```
   .venv\Scripts\activate
   ```
   The prompt now starts with `(.venv)`. From now on, use **`python`**, not `py`. `py` can still start a different Python. `update.bat` finds `.venv` by itself, so it doesn't need this step.
5. **sciebo desktop client.** Install it from https://hochschulcloud.nrw and sign in with your own sciebo account.
   - In the client, sync the folder *Power Quality -group 3-2026_27 winter → Lab Data for power quality*. Syncing only that folder is enough.
   - Wait until the `common_YYYY-MM-DD.db` files are on your disk.
   - Copy the folder path from the Explorer address bar. It depends on what you synced, for example:
     `C:\Users\<you>\Sciebo\Power Quality -group 3-2026_27 winter\Lab Data for power quality`
6. **Test that everything works** (about 20 s):
   ```
   python tests\test_ingest_synthetic.py
   ```
   The last line must say `RESULT: all checks passed`.

**Changing package versions:** only one person upgrades. They change `requirements-lock.txt`, run all three tests in `tests\` and send the new file to the team. Everyone else then runs the `pip install -r requirements-lock.txt` line again. `requirements.txt` holds only the minimum versions and is a fallback, not the team setup.

## 1b. Optional: download from sciebo without the desktop client (WebDAV)

The desktop client (step 3) is the **recommended** way. Use this only if you can't or don't want to install the client.

The script `ingest\sciebo_sync.py` lists the sciebo folder over WebDAV and downloads every `common_YYYY-MM-DD.db` that is new or has changed. It only **reads** from sciebo: it never uploads, moves or deletes anything there. Each download goes to a `.part` file first, so `ingest.py` never sees a half-downloaded file.

What it needs: **your own** sciebo app password. Never use someone else's, for example the collector's from `sciebo.ini`.

1. **Create an app password.** In sciebo (web), go to Settings → Security → create a new app password, and name it, for example, "ITS laptop".
2. **Make your settings file.** Copy `sciebo_sync.ini.example` to `sciebo_sync.ini` in this folder, then fill in three lines:
   - `url`: your WebDAV address of the folder. Find the start of it in sciebo under Settings (bottom left) → WebDAV, then add the folder path as it appears in *your* sciebo. Write spaces as `%20` and @ as `%40`.
   - `user`: your sciebo ID.
   - `app_password`: the app password from step 1. You can leave it empty, and the script then asks for it each time. A scheduled run can't ask, so it needs the password in the file or in the environment variable `SCIEBO_APP_PASSWORD`.
3. **Keep the file private.** `sciebo_sync.ini` stays on your laptop. Never send it, zip it or commit it; `.gitignore` already excludes it. If the password leaks, revoke it in sciebo (Settings → Security) and create a new one.
4. **Download.** The first time, this fetches every day file, about 150 MB each:
   ```
   python ingest\sciebo_sync.py --ini sciebo_sync.ini --dest data --list
   python ingest\sciebo_sync.py --ini sciebo_sync.ini --dest data
   python ingest\ingest.py --src data --db its.duckdb
   ```
   `--list` only shows what is on sciebo. Every later run downloads only the new and changed files.
5. **With `update.bat`:** it runs this download step automatically whenever `sciebo_sync.ini` exists, and saves the files into its `SRC` folder. Set `SRC` to a local folder, for example `%~dp0data`.

## 2. Load the data

```
python ingest\ingest.py --src "C:\Users\<you>\Sciebo\Power Quality -group 3-2026_27 winter\Lab Data for power quality" --db its.duckdb
```

Replace `<you>` with your Windows user name, or better, paste your own path from step 1.5. Keep the quotes.

- **First run:** it loads every day file. A full real day takes about 10 s.
- **Later runs:** it only loads new files, plus any file whose size or time changed. Today's file is replaced every hour, and a finished day is uploaded once more, complete. A reloaded day replaces its old rows, so nothing is counted twice.
- **Output:** each file prints one line, for example `common_2026-11-28.db: loaded in 9.3 s - 433,240 readings, 16,006,981 values ...`.
- **Size:** `its.duckdb` grows by about **120 MB per day**. If that's too much, `--plans fast,slow` leaves out the raw 60 s harmonics. Their 10-minute averages are always loaded.
- **Old names:** harmonic names from collector v1.0.2 (`h_u_l1_4`) are renamed to the v1.0.3 names (`u_l1n_h05_v`), the same way `extract.py` v1.0.3 does it.

To see what is inside one day file:
```
python ingest\ingest.py --inspect "C:\...\common_2026-11-28.db"
```

## 3. Data health report

```
python ingest\health_report.py --db its.duckdb --out health --days 7
```

This writes `health\health_report_<last day>.html`. Open it in your browser. CSV copies of every table are in the same folder. The report shows, for each meter, UTC day and plan (fast 1 s, slow 10 s, harmonics 60 s):

- **Completeness:**
  - Big number: share of samples while the collector was running.
  - Small number: share of a full day.
  - Colours: green from 99 %, yellow from 95 %.
- **Gaps:** gaps of at least 5 s (fast), 30 s (slow) or 180 s (harmonics), with their times in Berlin time. Shorter gaps are only counted. The 3 s gap per minute of v1.0.2 shows up there.
- **Outages:** from the collector's own `offline` / `online … back after N s` lines, separately for the main and the harmonics connection.
- **Status events per day** and the list of loaded files with their collector version.

Example: `examples\health_report_2026-11-28_real.html`.

## 4. EN 50160 weekly tables

```
python en50160\run_en50160.py --db its.duckdb --out en50160_out
```

This writes three CSV files:

- `en50160_weekly.csv`: one row per week, meter, parameter and phase.
- `en50160_meter_summary.csv`: a meter passes only if all 3 phases pass.
- `en50160_events.csv`: dips and swells of 1 s or longer.

How weeks are judged:

- A week runs Monday to Monday, Berlin time.
- A week gets PASS or FAIL only when at least 90 % of its intervals are valid. Until then the verdict is **NO_DATA**, which is normal for the first days.
- The rules are explained in `en50160\EN50160_evaluation_rules_v0.2.md`.

From Python, for example in the dashboard:

```python
import sys, duckdb
sys.path += ["ingest", "en50160"]
import en50160_weekly as en, health_report as hr
con = duckdb.connect("its.duckdb", read_only=True)
weekly = en.weekly_table(con)          # pandas DataFrame
health = hr.health_tables(con, days=7) # dict of DataFrames
```

## 5. Everything at once

Open `update.bat` in Notepad and set the `SRC=` line to your sciebo folder from step 1.5. Leave out the quotes; `%USERPROFILE%` stands for `C:\Users\<you>`. From then on, run `update.bat`. It uses the Python in `.venv` automatically, and falls back to `py` only if there is no `.venv`. It does steps 2, 3 and 4, plus the WebDAV download first if `sciebo_sync.ini` exists. It writes `its.duckdb`, `health\` and `en50160_out\` next to itself.

`update.bat` doesn't pause at the end, so it can run unattended:

- **To read the output yourself,** start it from a cmd window in this folder rather than by double-click, because a double-clicked window closes at the end.
- **To run it on a schedule,** use Windows Task Scheduler → Create Basic Task → daily, for example at 02:00 → Start a program:
  - Program: `cmd.exe`
  - Arguments: `/c update.bat >> update.log 2>&1`
  - Start in: this folder
- **To check a run,** look in `update.log`. Every run ends with either `update done` or `update FAILED`. The exit code is 0 or 1, which Task Scheduler shows as "Last Run Result".

## What is in its.duckdb

| Table / view | Content |
|---|---|
| `raw(meter_id, plan, ts_utc, signal, value, file_day)` | Every value, one row per value |
| `readings(meter_id, plan, ts_utc, latency_ms, file_day)` | One row per reading, used for completeness and read times |
| `agg(meter_id, rate, ts_utc, signal, avg, min, max, n, file_day)` | The collector's 1-minute and 10-minute averages. `ts_utc` is the interval start |
| `status(meter_id, ts_utc, event, detail, file_day)` | Collector status history |
| `signals`, `file_meta`, `meter_info`, `ingest_log` | Signal names per layout, the files' meta table, meter names, one row per loaded file |
| Views `pq_1s`, `pq_10min`, `pq_1min` | What the EN 50160 code reads |

All times are UTC without a time zone. Signal names are the collector's: `u_l1n_v`, `p_l1_w`, `thd_u_l1_pct`, `u_l1n_h05_v`, `i_l1_h03_a`, … Run `extract.py data --list` on the lab PC to see all of them.

## Troubleshooting

| You see | Meaning | What to do |
|---|---|---|
| `'py' is not recognized` | Python isn't installed, or was installed without the launcher | Install Python 3.13 from python.org with "py launcher" ticked |
| `No Python at ...` / `py -3.13` not found | Python 3.13 isn't installed | Install Python 3.13 from python.org |
| `No module named 'duckdb'` (or pandas / numpy) | The venv isn't active, or `py` started another Python | Run `.venv\Scripts\activate` and use `python`, or call `.venv\Scripts\python.exe` directly. If `.venv` doesn't exist yet, do section 1 step 3 |
| `...activate ... cannot be loaded because running scripts is disabled` | You're in PowerShell, not cmd | Use a cmd window, or in PowerShell run `.venv\Scripts\Activate.ps1` after `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| Different results than a teammate | Different package versions | Everyone runs `python -m pip install -r requirements-lock.txt` in their own venv; compare with `python -m pip freeze` |
| `Folder not found: …` | Wrong `--src` path | Copy the path from the Explorer address bar, and keep the quotes |
| `0 day file(s)` | The folder is right but empty, or sciebo hasn't synced yet | Check the sciebo client. Files must be named `common_YYYY-MM-DD.db` |
| `common_….db: NOT loaded (DatabaseError …)` | sciebo was replacing the file at that moment, or it's only half downloaded | Run again later. The other files are loaded anyway |
| `NOT loaded (… not a common collector day file …)` | The file isn't from the common collector | Ignore it, or remove it from the folder |
| `IO Error: Could not set lock on file "its.duckdb"` | Another program (dashboard, notebook, second cmd window) has the DB open | Close it, then run again |
| `ingest_log is empty: run ingest.py first` | `health_report.py` was started before anything was loaded | Run step 2 first |
| `sciebo answered 401 Unauthorized` (sciebo_sync) | Wrong user or password, or you used your login password | Use an **app** password (sciebo → Settings → Security) |
| `sciebo answered 404` / `405` (sciebo_sync) | Wrong WebDAV url | Copy the WebDAV start from sciebo Settings and add the folder path as it appears in *your* sciebo. Write spaces as `%20` |
| `No app password: …` (sciebo_sync) | A scheduled run can't ask for the password | Put it in `sciebo_sync.ini` or set `SCIEBO_APP_PASSWORD` |
| `size changed during download, skipped` | sciebo replaced today's file while it was downloading | Nothing to do: the next run gets it |
| Every EN 50160 verdict is `NO_DATA` | Less than 90 % of the week is valid | Normal until a full Monday-to-Monday week is recorded |
| Completeness 95–99 % with about 1,300 "small gaps" per day | Collector v1.0.2: 3 s gap every minute | Fixed in collector v1.0.3. Nothing to do here |
| `its.duckdb` is getting big | About 120 MB per day | Use `--plans fast,slow` (then run once with `--force` to rebuild), or start a new DB file |

## Tested

All tests ran on 28 Nov 2026 with Python 3.13 and two package sets: DuckDB 2.0.1 / pandas 3.0.5 / numpy 2.5.3, and the older DuckDB 1.1.3 / pandas 2.2.3 / numpy 2.1.3. Every command in this README was run from this folder layout on Linux, with `python3` in place of `py`.

- **Real day file:** `common_2026-11-28.db` (v1.0.2, 148 MB) loaded in 9 s.
  - Completeness was 96.7–98.3 %, the same as in the status doc.
  - THD calculated from the renamed harmonics equals each meter's own THD.
- **Synthetic test:** `tests\test_ingest_synthetic.py`, 31 checks. Its day files are written by the collector's own `store.py`. It checks:
  - no double loading, and reloading a grown file
  - the renaming, compared with `janitza_map.canonical`
  - the 10-minute values, compared with `extract.py`
  - completeness, gaps and outages
  - the EN 50160 run on the result
- **EN 50160 rules:** `tests\test_en50160_synthetic.py` (synthetic week).
- **WebDAV download:** `tests\test_sciebo_sync.py` runs against a **local WebDAV mock server**. It wasn't tested against the real sciebo, because that needs a personal app password. It checks:
  - new and changed files are downloaded, and nothing is downloaded twice
  - other files are ignored
  - only PROPFIND and GET requests are sent
  - a wrong password stops the script without printing the password
  - plain http to a real host is refused

  The real `common_2026-11-28.db` also went through the mock and then `ingest.py`, and gave the same result as above.
- **Windows (30 Nov 2026):** Windows 11, Python 3.13.7, in a `.venv` with exactly the versions in `requirements-lock.txt` (DuckDB 2.0.1 / pandas 3.1.1 / numpy 2.5.5). `test_ingest_synthetic.py` and `test_sciebo_sync.py` print `RESULT: all checks passed`. `update.bat` ran end to end on 4 real day files from the sciebo-synced folder.
- **Not tested:** Task Scheduler, the real sciebo WebDAV, and a full week of real data (all EN 50160 verdicts are still `NO_DATA`).
