# Project status and next steps

ITS Case Study 1 – Power and Power Quality Measurements on the GM Campus (TH Köln, Campus Gummersbach).
Last update: 30 Nov 2026.

- **Team:**
  - Mayank: NILM models, dashboard design
  - Anwar Hosen: coordination, data acquisition
  - Kareem Yaseen: requirements, power quality
  - Shervin: smart alerts, testing, report
- **Supervisors:** Prof. Dr. Michael Freiburg, Prof. Dr. Felix Hackelöer.
- **Partner:** facility management (Thomas Richter).
- **Meetings:** Fri 4 Dec, 18 Dec, 15 Jan, 29 Jan, 12 Feb. **Submission:** 26 Feb 2027.

---

## 1. Where we stand

| Part | Status |
|---|---|
| **Data collection** | Common collector **v1.0.3** runs on lab PC F10-HSDT-72 (since 27 Nov 19:48; v1.0.3 since 30 Nov 10:40). It reads the five released UMG 800 meters, read-only: 35 values/s, 22 values/10 s, 244 harmonics/min. Runbook: [LAB_PC_RUNBOOK.md](LAB_PC_RUNBOOK.md) |
| **Data transfer** | Hourly upload of one SQLite file per day to sciebo (*Power Quality -group 3-2026_27 winter → Lab Data for power quality*). About 155 MB per day |
| **Data quality** | No outage since the start. 1-s completeness 96.7–98.3 % until 30 Nov (v1.0.2 harmonics delay); about 100 % expected from 1 Dec (v1.0.3: +60 rows/min, `late 0`, confirmed on site) |
| **Analysis pipeline** | Built by a teammate (to be pushed to `analysis/` by him): sciebo files → **DuckDB**, data health report, weekly **EN 50160** evaluation (rules v0.2). Tested on real data, and on Mayank's laptop (WSL, Python 3.14): all tests pass |
| **First PQ results** (28 Nov, indicative) | Voltage 228.4–236.3 V, frequency 49.91–50.05 Hz, THD-U ≤ 2.62 %, unbalance ≤ 0.21 %: all well inside EN 50160. Closest to a limit: harmonic h15, 95th percentile 0.42 % vs 0.5 %. No dips or swells ≥ 1 s |
| **NILM** | Public data tools ready (PLAID, BLOND → `nilm/`). Own labelled switching sessions still to do |
| **Dashboard** | Design of 6 Nov (5 screens) approved; implementation next (Python Dash on DuckDB) |
| **Forecast** | Starts once about 3 weeks of data are available |

---

## 2. Facts from the data (27–30 Nov)

- **Night base load (01–05 h):** R2115 0.98 kW, R2239 0.30, R3105 0.79, R3214 1.00, R3236 1.53 kW.
- **R2115** rises from about 1.0 to **4.3 kW at 07:00 on a Saturday.** Possibly a timer-controlled load (heating, ventilation?). Question for facility management.
- **THD-I is high at low load** (e.g. R2239 about 80 % average at 0.3 kW). That's expected for small electronic loads: THD-I relates to a small fundamental. For judging equipment stress, TDD is the better measure.
- **Harmonic interpretation verified:** THD calculated from the harmonic values equals the meters' own THD, e.g. R3105 THD-I 17.1 % vs 17.0 %.
- **Not available over Modbus:** flicker (Pst/Plt), the meters' event logs, transients. Dips and swells only from 1-s values, i.e. events of about 1 s or longer.

---

## 3. Collector versions

| Version | Date | Change |
|---|---|---|
| 1.0.0 | 27 Nov | 34 core values every second, day databases, sciebo upload, only the five meters, read-only |
| 1.0.1 | 27 Nov | Fix: `%20` / `%40` in the sciebo address made the program crash at start |
| 1.0.2 | 27 Nov | Janitza list without double reads; official Janitza names for the core values |
| **1.0.3** | 28 Nov (installed 30 Nov) | Harmonics on their own connection (no 3-s gaps); harmonic names by order (`u_l1n_h05_v`, `i_l1_h03_a`) |

---

## 4. Open points and risks

| Point | Who | When |
|---|---|---|
| **IT approval for continuous recording** (incl. Christmas) and **no automatic restarts** for F10-HSDT-72 | Anwar, with Prof. Freiburg in copy | Now |
| Thomas Richter's OK for the common collector and the sciebo upload | Same mail | Now |
| Confirm that uploads land in the new sciebo folder; then delete the old *Group 3 → Lab Data for power quality* | Anwar | 30 Nov |
| Replace the sciebo app password that was visible in a screenshot | Anwar | Soon |
| Share *Lab Data for power quality* **read-only** with the other two teams and the supervisors | Anwar / folder owner | This week |
| Tell the other team: their recording stopped on 27 Nov (session signed out); their `config.py` contains the unreleased 139.6.51.141 | Anwar | This week |

---

## 5. Next steps

### Build order (one step at a time, each tested with real data)
1. ✅ Collector on the lab PC, sciebo upload.
2. ✅ Ingest → DuckDB, data health report, EN 50160 weekly evaluation (teammate's package).
3. **Dashboard** (Python Dash, look of the 6 Nov design, German and English) on the DuckDB tables:
   - Overview, Meter detail, Power quality and energy, NILM lab, Forecast (new), Admin / collector status.
4. **NILM:**
   - Event detection on 1-s P and Q per phase (threshold about 250 W; noise on R3105 L1 about ±130 W).
   - Features: ΔP, ΔQ, ΔS, PF, ΔTHD-I, phase, on-time, time of day.
   - Classification: Random Forest / gradient boosting.
   - Regression: W per device and kWh per day.
   - Ground truth: 2–3 labelled switching sessions in December, at least 20–30 events per device class.
5. **Maintenance hints** (condition monitoring, no failure prediction):
   - signature drift
   - abnormal cycles
   - base-load creep
   - stress indicators: THD-I, crest factor, neutral current, unbalance
6. **Next-day forecast:**
   - Hourly kWh per meter.
   - Baselines: same weekday last week, and the hour-of-week mean.
   - Model: gradient boosting with lags (24 h, 168 h), calendar and temperature (Open-Meteo).
   - It must beat the baseline (MAE/MAPE, rolling test).

### Plan up to submission

| Meeting | Ready by then |
|---|---|
| Fri 4 Dec | Approval mail sent; data health report week 1; dashboard Overview + Meter detail; switching session 1 |
| Fri 18 Dec | Power quality page + first full-week EN 50160 verdicts (week 30 Nov–7 Dec); event detection; smart alerts; switching session 2; Christmas recording running |
| Fri 15 Jan | NILM classifier v1 + W per device; Christmas analysis; forecast baselines |
| Fri 29 Jan | Forecast model vs baseline; maintenance indicators; NILM and Forecast pages; German/English |
| Fri 12 Feb | Freeze, evaluation, report draft |
| Fri 26 Feb | Submission |
