# Lab PC runbook – common collector on F10-HSDT-72

Everything that was done on the lab PC, the current setup, and how to operate it.
Last update: 7 Dec 2026, evening (v1.5.2, autostart level 1, Telegram bot, Healthchecks.io alarm in the group, status link, team data reference).

---

## 1. Fixed facts

| Item | Value |
|---|---|
| Lab PC | **F10-HSDT-72**, room 2204, login with Campus-ID. The only PC that can reach the meters |
| Rules (lab e-mail, 13 Nov 2026) | Modbus TCP, port 502, unit ID 1, **function code 03 only (read)**. "Es dürfen keine weiteren Aktionen durchgeführt werden, als das Auslesen der Register auf den obenstehenden Geräten. Alles Weitere müsste mit Thomas abgesprochen werden." Anything else must be agreed with Thomas Richter (facility management) first. We never touch the meters' wiring |
| Windows session | The collector runs in **Anwar's session (ahosen)** |
| Folder | `C:\ITS_COLLECTOR\common-collector` |
| Python | **`py`** (Python 3.14.10). `python` is **not** on the PATH on this PC |
| Collector version | **1.5.2** (since 7 Dec 2026, 16:16) |
| Serves | All three groups (Group 1 and 3 requirements, Group 2's merged on 5 Dec). Group 2's own collector was stopped on 7 Dec at about 12:00 |
| Day files on the PC | `data\common_YYYY-MM-DD.db`, one per **UTC** day (new file at 01:00 German winter time). Deleted locally after `keep_days` = 7, only once sciebo has confirmed the day file **and** its zip |
| sciebo target | Account ahosen@th-koeln.de, folder **Power Quality -group 3-2026_27 winter → Lab Data for power quality** |
| Data size | About **450 MB per day** in sciebo (day file + zip), about 36 GB by 26 Feb 2027; sciebo quota 60 GB |

### The five released meters (no others allowed)

| ID | Janitza name | IP address |
|---|---|---|
| R2115 | UMG 2.115 | 139.6.51.92 |
| R2239 | UMG 2.239 | 139.6.51.142 |
| R3105 | UMG 3.105 | 139.6.51.143 |
| R3214 | UMG 3.214 | 139.6.51.144 |
| R3236 | UMG 3.236 | 139.6.51.140 |

- **139.6.51.141 (UMG 2.215) is NOT released.** It is listed in `meters.csv` with `enabled = 0` for later, and still refused by `RELEASED` in `modbus_ro.py`. Only switch it on after a written release.

---

## 2. Current setup

### What is recorded (`collector.ini`, with the Janitza list)

| Plan | Every | Values per meter | Read requests | Connection |
|---|---|---|---|---|
| fast | 1 s | 66 (all former fast + slow values: U, I incl. N, P/Q/S/cos φ, f, THD, energy counters, TDD, crest, unbalance …) | 7 | main |
| iharm | 1 s | 52 current harmonics | 1 | main |
| harmonics | 60 s | 192 voltage harmonics (order 64 refused → stored empty) | 4 | second |
| averages | 1 min / 10 min | avg/min/max/n | – | – |

- Not available over Modbus: flicker (Pst/Plt), the meter's event log.
- Optional `[extra]` section in `collector.ini` for per-meter values (e.g. PE current on R3236): not active yet.

### Files in sciebo (all in *Lab Data for power quality*)

| File | Updated | Content |
|---|---|---|
| `common_YYYY-MM-DD.db` | every 60 min, final after the UTC day | full data, SQLite |
| `campus_day_YYYY-MM-DD.zip` | every 60 min, final after the UTC day | the same day as CSV per meter and rate, README with completeness |
| `campus_live.db` | every 60 s | last 15 min of 1-s readings, `latest`, `meters_now` |
| `campus_live_1min.csv` | every 60 s | 1-min averages of the last 60 min |
| `campus_history.db.gz` | every 60 min | 10-min values + harmonic spectra, last 7 days |

- Uploads: WebDAV over HTTPS, uploaded as `name.uploading` then renamed (never half a file). Live latency about 30–90 s.

### `sciebo.ini` (only on the lab PC, never in git, never photographed, never pasted in chat)
```
[sciebo]
enabled = yes
url = https://th-koeln.sciebo.de/remote.php/dav/files/ahosen%40th-koeln.de/Power%20Quality%20-group%203-2026_27%20winter/Lab%20Data%20for%20power%20quality
user = ahosen@th-koeln.de
app_password = <app password of ahosen>
upload_every_min = 60
keep_days = 7
live_every_s = 60
live_minutes = 15
live_csv_minutes = 60
day_zip = yes
day_zip_hourly = yes
history_every_min = 60
history_days = 7
[healthcheck]
alive_url = <Ping URL of "lab PC alive">
meters_url = <Ping URL of "all 5 meters online">
```
- The first line(s) must start with `#`, otherwise Python can't read the file.

### Autostart
| Level | What | Status |
|---|---|---|
| 1 | `ITS_common_collector.cmd` in ahosen's Startup folder: starts the collector when ahosen logs in | **Installed 7 Dec**, `check_autostart.bat` OK |
| 2 | Task Scheduler task "ITS common collector" at boot (`install_boot_task.bat`) | Not set up: needs admin rights and IT approval |

- `start_collector.bat` restarts the collector by itself 60 s after a crash.

### Alarms

| Alarm | Runs where | Catches | Delay |
|---|---|---|---|
| **Healthchecks.io → Telegram + e-mail** (permanent) | Healthchecks.io servers; laptop not needed | "lab PC alive": PC off, collector stopped, network down, uploads failing. "all 5 meters online": a meter delivers nothing | about 11 min (period 1 min + grace 10 min) |
| **Node-RED bot** (optional) | Mayank's laptop, only while it's on | `/status` (file ages in sciebo), `/now` (newest 1-min values) | on request; checks every 2 min |

- Healthchecks.io account: Mayank's smail account, project with 2 checks (`lab PC alive`, `all 5 meters online`), both Period 1 min / Grace 10 min, Telegram + e-mail switched on for both.
- The Telegram integration must point to the **group** "ITS data alarms", not to a private chat with HealthchecksBot (on 7 Dec the first connection went to Mayank's private chat and was moved to the group).
- Telegram group **"ITS data alarms"** with @its_campus_power_bot (Node-RED) and HealthchecksBot.
- **Status link:** healthchecks.io → BADGES → SVG link for all checks (3 states: up / late / down), pinned in the group. Open the link in the browser; Telegram's preview picture is not refreshed.
- The **Test!** button (Integrations → Telegram) sends a fake "The check TEST is DOWN" message. It only proves the connection; no real check is down.
- Team data reference for the other groups: Claude doc "Common collector data – reference for all teams" (updated 7 Dec for v1.5.2).
- What the collector sends to Healthchecks.io: the signal and one text line ("5/5 meters online"). No measurement data, IP addresses or passwords.
- Messages: "🔴 The check … is DOWN" = problem; "🟢 … is UP" = working again.

---

## 3. History

### 23–24 Nov – first logger
- `labkit/logger.py` stopped when the PC went to sleep. Lesson: keep Windows awake (built into the collector).

### 27 Nov – common collector v1.0.0–1.0.2 installed (Mayank + Anwar)
- Signed in as ahosen. Lesson: **never sign anyone out**; use "Switch user".
- `py` instead of `python`. Config-parser bug with `%40` hot-fixed (fixed in v1.0.1). Upload folder fixed.
- Group 2's Janitza list (11,031 values) copied into `maps\`; `check_map.py` confirmed the core addresses.

### 28 Nov – data check → v1.0.3
- 3-s gap every minute (harmonics blocked 1-s reads) → harmonics on their own connection.
- Harmonic names corrected against the meters' THD values.

### 30 Nov – v1.0.3 installed, sciebo folder moved
- Lesson: Explorer hides extensions; `sciebo.ini.example` ≠ `sciebo.ini`. Use the **WebDAV** address, not the browser address.

### 3 Dec – our collector stopped at about 12:51
- Gap 3 Dec 12:51 – 7 Dec 14:50 is covered only by Group 2's files (100 % complete, checked). Import into our files: offered, not yet decided.

### 7 Dec – v1.5.x, autostart, alarms
1. Group 2's collector stopped at about 12:00.
2. **v1.5.0** at 14:50: one collector for all groups, all values at 1 s, own file names, daily zip. `live_failed ZoneInfoNotFoundError` (Windows Python has no time-zone table).
3. **v1.5.1** at 14:58: `berlin_time.py` fallback. All 5 meters online on both connections, 0 errors. Catch-up zips for 27 Nov – 3 Dec uploaded; local 27–29 Nov deleted safely.
4. **Autostart level 1** installed and checked.
5. **Telegram bot:** group "ITS data alarms", Node-RED flow on the laptop. Fixes: Bot-Name must be the username `its_campus_power_bot`; URLs in quotes; `CAMPUSID` placeholder replaced. `/status` OK.
6. **v1.5.2** at 16:16: Healthchecks.io signals (`heartbeat.py`). Ping URLs added under `[healthcheck]` in `sciebo.ini`. `py heartbeat.py --test` OK, `ping_on`, `meters_all_on 5/5`, both checks green.
7. **Healthchecks.io → Telegram:** Test! message first arrived in the private chat → integration redone in the group "ITS data alarms"; e-mail added; "My First Check" deleted; status badge link pinned in the group.
8. **Team data reference** rewritten for v1.5.2 (files, value names, tested Python examples, status and alarms, data coverage, changes for groups 1 and 2).
9. The sciebo app password and the Ping URLs were pasted in chat / shown in a screenshot → replace the app password (section 4).

---

## 4. How to …

### Check that it runs
- From anywhere: Healthchecks.io both checks green, or `/status@its_campus_power_bot` (laptop on).
- At the PC: unlock ahosen's session; window *"Campus collector - do not close"* open; latest summary shows 5 × `online`, `errors 0`, fast and iharm +60 per minute.

### Start after a restart of the PC
- Log in as ahosen: the collector starts by itself (autostart level 1). If not: double-click `start_collector.bat`.
- Expect `Common collector 1.5.2`, `ping_on`, 10 × `online`, after 1 min `meters_all_on 5/5`.

### Stop
- Close the black window. Never sign out, never shut down. Lock with Windows key + L.
- Planned stop longer than 10 min → Healthchecks.io will alarm. Optional: pause the checks on healthchecks.io first.

### Update to a new collector version
1. Extract the zip to `C:\ITS_COLLECTOR` → "Replace the files". `sciebo.ini`, `data\`, `maps\` stay (not in the zip). Copying while the collector runs is safe.
2. Close the collector window, double-click `start_collector.bat`, check the version line.

### Replace the sciebo app password
1. sciebo → Settings → Security → new app password.
2. Put it in `sciebo.ini` → Ctrl+S → restart the collector.
3. Check that `campus_live.db` in sciebo gets a new time.
4. Only then revoke the old password.

### Test the alarm path without losing data
- `py heartbeat.py --test` (sends one signal to each check).
- healthchecks.io → Integrations → Telegram (group line) → **Test!** → the message must appear in "ITS data alarms".

### Real alarm test (costs about 11 min of data, only if needed as proof)
- Close the collector window, wait about 11 min → "lab PC alive is DOWN" in the group → start `start_collector.bat` → "is UP".

### Planned stop longer than 10 minutes
- healthchecks.io → open each check → **Pause**. The check resumes by itself with the next signal after the restart.

### Get data
```
py extract.py data --list
py extract.py data --meters R3105 --signals p_l1_w,q_l1_var --rate raw
```
- Or from sciebo: `campus_day_YYYY-MM-DD.zip` (CSV) for anyone without Python.

---

## 5. Troubleshooting

| You see | Meaning | What to do |
|---|---|---|
| Telegram "lab PC alive is DOWN" | No live upload for > 10 min | Check the PC (restart? logged out? window closed?). Log in as ahosen; autostart starts it |
| Telegram "all 5 meters online is DOWN" | A meter delivered nothing for > 10 min | `/status` or `meters_now` in `campus_live.db`; collector retries by itself |
| `ping_failed` | Healthchecks.io not reachable | Recording continues; logs `ping_ok` when it works again |
| `'python' is not recognized` | Normal on this PC | Use `py` |
| `STOP: … not one of the five released meters` | `meters.csv` was changed | Restore the original |
| `already running on this PC` | A second copy was started | Close it |
| `offline` for one / all meters | Meter or network | Wait; retried automatically |
| `values_refused … ULNHarmonics[63]` (15 lines) | Order 64 isn't offered | Normal |
| `upload_failed … 401` | Wrong user or app password | Fix `sciebo.ini`, restart |
| `upload_failed … 404` / `409` | Wrong folder in the url | Use the WebDAV address |
| `live_failed` | Live file not written/uploaded | Recording continues; retries every minute |
| `MissingSectionHeaderError` | First line of `sciebo.ini` without `#` | Add `#`, restart |
| Traceback | Bug | Photo to the team; go back to the previous version's files |

---

## 6. Open points (as of 7 Dec 2026)
- **Leaked sciebo app password** (pasted in chat on 7 Dec): replace it (section 4).
- **IT mail to Mr. Blumberg:** autostart level 2, exclude the PC from Windows Update restarts, continuous recording over Christmas.
- **Restart test** of autostart level 1.
- **Tell Prof. Freiburg** about Healthchecks.io (outside service, only alive signals).
- **Tell Groups 1 and 2:** share the folder read-only; Group 2 adapts to `campus_live.db` / `campus_history.db.gz`; Group 1 stops using plan name `slow`.
- **PE current:** `find_groups.py` or ask Thomas Richter.
- **Gap 3–7 Dec:** import Group 2's data, if wanted.
- **10-s plan** (keep all at 1 s / split / restore): open; default all at 1 s.
- **Push repo update v1.5.2** to GitHub (58 tests pass).
- Credit Group 2's ideas in the report.
