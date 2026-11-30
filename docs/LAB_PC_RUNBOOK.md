# Lab PC runbook – common collector on F10-HSDT-72

Everything that was done on the lab PC, the current setup, and how to operate it.
Last update: 30 Nov 2026.

---

## 1. Fixed facts

| Item | Value |
|---|---|
| Lab PC | **F10-HSDT-72**, room 2204, login with Campus-ID. The only PC that can reach the meters |
| Rules (lab e-mail, 13 Nov 2026) | Modbus TCP, port 502, unit ID 1, **function code 03 only (read)**. "Es dürfen keine weiteren Aktionen durchgeführt werden, als das Auslesen der Register auf den obenstehenden Geräten. Alles Weitere müsste mit Thomas abgesprochen werden." Anything else must be agreed with Thomas Richter (facility management) first |
| Windows session | The collector runs in **Anwar's session (ahosen)** |
| Folder | `C:\ITS_COLLECTOR\common-collector` |
| Python | **`py`** (Python 3.14.10). `python` is **not** on the PATH on this PC |
| Collector version | **1.0.3** (since 30 Nov 2026, 10:40) |
| Day files on the PC | `C:\ITS_COLLECTOR\common-collector\data\common_YYYY-MM-DD.db`, one per **UTC** day (new file at 01:00 German winter time) |
| sciebo target | Account ahosen@th-koeln.de, folder **Power Quality -group 3-2026_27 winter → Lab Data for power quality** (since 30 Nov 2026, about 11:30; before: Group 3 → Lab Data for power quality) |
| Data size | About **155 MB per day** for all five meters (full day 29 Nov: 154.2 MB) |

### The five released meters (no others allowed)

| ID | Janitza name | IP address |
|---|---|---|
| R2115 | UMG 2.115 | 139.6.51.92 |
| R2239 | UMG 2.239 | 139.6.51.142 |
| R3105 | UMG 3.105 | 139.6.51.143 |
| R3214 | UMG 3.214 | 139.6.51.144 |
| R3236 | UMG 3.236 | 139.6.51.140 |

- **139.6.51.141 (UMG 2.215) is NOT released.** The collector refuses every address that isn't in this list (`modbus_ro.py`, `meters.csv`).

---

## 2. History: what was done on the lab PC

### 23–24 Nov 2026 – first logger (lab kit)
- Our first logger (`labkit/logger.py`, CSV files) ran, but **stopped when the PC went to sleep** (23 Nov, 15:41).
- Lesson: the program must keep Windows awake. Built into the common collector.

### 27 Nov 2026 (evening, Mayank + Anwar) – common collector installed
1. **Signed in as ahosen.**
   - The other team's Windows session had been signed out earlier. That stopped their collector.
   - Lesson: **never sign anyone out**; use "Switch user".
2. **Unzipped** common-collector v1.0.0 to `C:\ITS_COLLECTOR\common-collector`. Not to the network drive Z: (only 5 GB), and not to OneDrive.
3. **Python:** `python --version` → "not recognized"; `py --version` → Python 3.14.10. From then on, `py` everywhere.
4. **Janitza list:** not found on the PC (the other team's files are in their private user folder). First run with the 34 core values only.
5. **Changed `start_collector.bat`** from `python collector.py` to `py collector.py`. Fixed in the delivered files since v1.0.1.
6. **`py collector.py --plans`** → 34 core values, 2 read requests per second.
7. **`py collector.py --test 120`** → all 5 meters online, 61 rows per minute, 0 errors, about 5 ms per read.
8. **`py extract.py data --meters R3105 --signals u_l1n_v,p_l1_w,p_total_w --rate raw`** → plausible values: U L1 about 230.8 V, P L1 about 1,377 W, P total about 2,600 W, one row per second.
9. **sciebo app password** created for ahosen ("lab collector"). The first password was visible in a screenshot and should be replaced.
10. **First start failed:** `InterpolationSyntaxError … '%40th-koeln.de'`. The `%` in the WebDAV address was misread by Python's config parser (a bug in our code). Hot-fixed on the PC (`ConfigParser(interpolation=None)` in `sciebo_upload.py`). Fixed for good in v1.0.1.
11. **Upload landed in the wrong folder** (sciebo top level), because the `url` had no folder part. Fixed to `…/Group%203/Lab%20Data%20for%20power%20quality`.
12. **Janitza list added:** the other team's `janitza-default_mappings.csv` (Janitza DefaultList, 11,031 values) was copied into `maps\`.
13. **`py check_map.py --meter R3105`** → 22 core addresses identical, live, to the Janitza values. The list itself confirms 32 of our 34 addresses (1020 and 1022 are not in the list). Result in `maps\core_equivalents.csv`.
14. **Switched to v1.0.2** at 20:42 (Janitza list without double reads):
    - fast: 35 values, 3 read requests per second
    - slow: 22 values, every 10 s
    - harmonics: 244 values, every 60 s
    - 3 `values_refused` lines per meter (voltage harmonic 63 doesn't exist). Normal.
15. Left running, PC locked with Windows key + L.

### 28 Nov 2026 – data check (laptop)
Day files 27 and 28 Nov analysed. Two problems found, both fixed in **v1.0.3**:
- **3-second gap every minute in the 1-second data:** the harmonics read takes about 3 s and blocked the 1-second reads. 1-s completeness was only 96.7–98.3 %. Fix: harmonics get their own connection.
- **Wrong harmonic names:** checked against the meters' own THD values.
  - Voltage position k = order k+1, in V.
  - Current position k = odd order 2k+1 (1, 3 … 25), in A.
  - New names: `u_l1n_h05_v`, `i_l1_h03_a`. `extract.py` renames the old names.
- The recording ran **without interruption over the weekend** (29 Nov: a full day, 154.2 MB).

### 30 Nov 2026 – v1.0.3 installed, sciebo folder changed
1. **v1.0.3 installed** at about 10:38: closed the collector window, unzipped the v1.0.3 zip over the folder ("Replace the files"). `sciebo.ini`, `data\` and `maps\` stayed.
2. `py collector.py --plans` → `Common collector 1.0.3`, fast 35 / slow 22 / harmonics 244.
3. Started `start_collector.bat` at 10:40:28:
   - 10 × `online` (5 main + 5 harmonics connection), 15 × `values_refused` (harmonic 63, normal)
   - **fast +60 per minute on every meter, `late 0`, `errors 0`.** Fix confirmed on the real meters.
   - harmonics about 3 s per read on their own connection
   - `sciebo uploaded common_2026-11-30.db 64.8 MB`
4. **sciebo folder moved** to *Power Quality -group 3-2026_27 winter → Lab Data for power quality*. The collector kept uploading to the old path, because:
   - the change was first made in **`sciebo.ini.example`**, which the collector never reads. Explorer hides file extensions on this PC: "sciebo.ini" shown there is really `sciebo.ini.example`, and "sciebo" (type *Configuration settings*) is the real `sciebo.ini`.
   - the first try used the **browser address** (`…/apps/files/files/…?dir=…`) instead of the **WebDAV address**.
5. **Fixed** in the real `sciebo.ini`:
   ```
   url = https://th-koeln.sciebo.de/remote.php/dav/files/ahosen%40th-koeln.de/Power%20Quality%20-group%203-2026_27%20winter/Lab%20Data%20for%20power%20quality
   ```
   Then the collector was restarted. **To check:** after the restart, the `uploaded` line appears and "Geändert" in the new folder matches its time.

---

## 3. Current configuration

### `sciebo.ini` (only on the lab PC, never in git, never photographed)
```
[sciebo]
enabled = yes
url = https://th-koeln.sciebo.de/remote.php/dav/files/ahosen%40th-koeln.de/Power%20Quality%20-group%203-2026_27%20winter/Lab%20Data%20for%20power%20quality
user = ahosen@th-koeln.de
app_password = <app password of ahosen, "lab collector">
upload_every_min = 60
keep_days = <60–120>
```
- **`url`** must be the **WebDAV** address (`/remote.php/dav/files/…`), not the address from the browser bar. Spaces = `%20`, @ = `%40`.
- **`keep_days`:** local day files are deleted after this many days, and only after sciebo has confirmed the same size. 60–120 is fine: C: has about 409 GB free.

### What is recorded (`collector.ini`, with the Janitza list)

| Plan | Every | Values per meter | Read requests |
|---|---|---|---|
| fast | 1 s | 35: U L-N/L-L, I L1–L3 + N, P/Q/S/cos φ per phase and total, f, THD-U, THD-I, PF total | 3 |
| slow | 10 s | 22: energy counter, TDD, crest factor, unbalance U and I, THD-I N, min/max memory | 7 |
| harmonics | 60 s (own connection) | 244: U orders 1–63, I odd orders 1–25 | 5 |
| averages | 1 min / 10 min | avg/min/max/n of all values (harmonics: 10 min only) | – |

- Not available over Modbus: flicker (Pst/Plt), the meter's event log, distortion power D as a total, voltage harmonic 63.

### Files in `C:\ITS_COLLECTOR\common-collector`
- **Program files** (from the zip): `collector.py`, `store.py`, `janitza_map.py`, `modbus_ro.py`, `sciebo_upload.py`, `extract.py`, `check_map.py`, `switchlog.py`, `collector.ini`, `meters.csv`, `core_signals.csv`, `start_collector.bat`, `sciebo.ini.example`, `README.md`, `tests\`
- **Only on the PC, never replaced:** `sciebo.ini`, `data\`, `maps\janitza-default_mappings.csv`, `maps\core_equivalents.csv`, `maps\check_R3105_*.csv`, `export\`

---

## 4. How to …

### Check that it runs
- Unlock Anwar's session. The window *"Common collector - do not close"* must be open.
- The latest summary must show all five meters `online`, `errors 0`, and `fast` rising by 60 per minute:
  ```
  R2115  online   rows: fast 181, slow 19 | errors 0, late 0, avg 33 ms per read
    +    online   rows: harmonics 4 | errors 0, late 0, avg 3202 ms per read
  ```

### Start after a restart of the PC
- Log in as ahosen and double-click `start_collector.bat` (in File Explorer, not in VS Code).
- Expect: `version 1.0.3`, 10 × `online`, and after 1 minute `sciebo uploaded …`.
- There's no autostart (that would need IT's approval).

### Stop
- Close the black window. Never press Ctrl+C in other windows, never sign out, never shut down.

### Update to a new collector version
1. Close the collector window.
2. Unzip the new zip **over** `C:\ITS_COLLECTOR\common-collector` → "Replace the files in the destination". `sciebo.ini`, `data\` and `maps\` aren't in the zip, so they stay.
3. `py collector.py --plans`: the first line must show the new version.
4. Double-click `start_collector.bat` and check as above.

### Change the sciebo target folder
1. In Explorer, turn on **View → File name extensions**, so `sciebo.ini` and `sciebo.ini.example` can be told apart.
2. `notepad C:\ITS_COLLECTOR\common-collector\sciebo.ini`. It must show `user = ahosen@th-koeln.de` and a real password, not `PASTE-APP-PASSWORD`.
3. Replace the `url` line with the **WebDAV** address of the new folder.
4. Check: `findstr /b "url" sciebo.ini` (shows only the url line).
5. Restart the collector, then check that the next `uploaded` line matches "Geändert" in the new folder.

### Get data for one team on the lab PC
```
py extract.py data --list
py extract.py data --meters R3105 --signals p_l1_w,q_l1_var --rate raw
py extract.py data --meters all --signals "u_*n_v,thd_u_*" --rate 10min --stats avg,max
```
- Output goes to `export\`. Open CSV files with Notepad: German Excel splits the commas wrongly.

### Switching session for NILM labels
- Run `py switchlog.py --on lights` **on a laptop next to the device**.
  - Keys: k kettle, l lights, p projector, f fan, c charger, x undo, q quit.
- Check before you start that the laptop clock matches the lab PC clock (both on internet time).
- Each device **10 × on/off**, at least 30 s on and 30 s off, one device at a time.
- Output: `switch_logs\switch_log_<date>.csv`.

---

## 5. Monitoring (from anywhere)
- sciebo → *Power Quality -group 3-2026_27 winter → Lab Data for power quality*:
  - "Geändert" of today's file is **less than about 70 minutes** ago, and the size grows.
  - One new file per day from 01:00.
- "Geändert" older than 2 hours → the recording has stopped (probably a PC restart). Anwar logs in and double-clicks `start_collector.bat`.
- On a laptop: `update.sh` / `update.bat` of the analysis package writes a health report with completeness per meter and day.

---

## 6. Troubleshooting

| You see | Meaning | What to do |
|---|---|---|
| `'python' is not recognized` | Normal on this PC | Use `py` |
| `STOP: … not one of the five released meters` | `meters.csv` was changed | Restore the original |
| `already running on this PC` | A second copy was started | Close it; one window is enough |
| `offline … timed out` for all meters | Network lost | Wait; retried automatically |
| `offline` for one meter | That meter doesn't answer | Wait; retried automatically, logged in `status` |
| `values_refused … ULNHarmonics[63]` (15 lines) | The meters have no voltage harmonic 63 | Normal |
| `sciebo upload_off no sciebo.ini` | `sciebo.ini` missing or misnamed (e.g. `sciebo.ini.txt`) | Rename to `sciebo.ini`, restart |
| `upload_failed … 401` | Wrong user or app password | Fix `sciebo.ini`, restart |
| `upload_failed … 404` / `409` | Wrong folder in the url | Check spelling, `%20`, and use the WebDAV address |
| `upload_failed … 403` | No write permission on the folder | The folder owner must give ahosen edit rights |
| Uploads still go to the old folder | `sciebo.ini.example` was edited, or the collector wasn't restarted | Section 4, "Change the sciebo target folder" |
| `config_error` (sciebo) | A broken line in `sciebo.ini` | The recording continues; fix and restart |
| `raw_paused` | Less than 5 GB free disk | 1-s values pause, the rest continues; free disk space |
| Python error text (Traceback) | Bug | Photo to the team; go back to the previous version's files |

---

## 7. Open points (as of 30 Nov 2026)
- **IT approval for continuous recording:** not yet given. Needed above all for the Christmas recording.
- **Thomas Richter's OK** for the common collector and the sciebo upload: not yet given.
- **Windows updates and automatic restarts** can stop the recording at any time. Ask IT to leave F10-HSDT-72 out of them for the recording weeks.
- **No autostart after a restart:** needs IT's approval (Startup folder shortcut).
- **The app password from 27 Nov** was visible in a screenshot. Revoke it and create a new one if not done.
- **The old sciebo folder** *Group 3 → Lab Data for power quality*: delete it once the new folder is confirmed to receive the uploads and has all files.
