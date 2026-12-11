# Campus Power Quality Monitoring with Load Identification (TH Köln)

ITS Case Study 1 – Power and Power Quality Measurements on the GM Campus, TH Köln, Campus Gummersbach, winter term 2026/27.

We record five Janitza UMG 800 meters on the campus every second, evaluate the power quality against EN 50160, and identify devices from the measured power (NILM) for maintenance hints and next-day energy forecasts.

```
5 × UMG 800 ──Modbus TCP, read-only (FC 03)──► collector (lab PC) ──► day files (SQLite) ──hourly──► sciebo
                                                                                                   │
                         laptop: analysis (DuckDB, health report, EN 50160) ◄──────────────────────┘
                                         ├──► dashboard (in progress)
                                         ├──► NILM: which device + how many watts
                                         └──► maintenance hints, next-day forecast
```

## Repository layout

| Folder | What | Status |
|---|---|---|
| [`collector/`](collector/) | **Common collector** for all three case-study teams: reads the five released meters (1 s / 10 s / 60 s), one database per day, hourly sciebo upload, `extract.py` for CSV | v1.0.3, running on the lab PC since 30 Nov 2026 |
| [`analysis/`](analysis/) | Ingest into DuckDB, data health report, weekly EN 50160 evaluation. Setup: [`analysis/README.md`](analysis/README.md) (own `.venv`, exact versions in `requirements-lock.txt`) | v0.3, tested on Windows 11 / Python 3.13 on 30 Nov 2026 |
| [`nilm/`](nilm/) | Public NILM data (PLAID, BLOND): download, features, load types | Ready; own labelled data follows |
| [`docs/`](docs/) | [Project status](docs/STATUS.md), [lab PC runbook](docs/LAB_PC_RUNBOOK.md) | Kept up to date |
| [`dashboard/`](dashboard/) | Python Dash dashboard on the DuckDB tables (look of the 6 Nov design, EN/DE) | v0.1: Overview, Meter detail, Power quality, Admin; NILM and Forecast pages are placeholders |

## Key facts

- **Measurement:**
  - **1 s** polling of 35 values (U, I, P, Q, S, cos φ, f, THD) per meter
  - 22 power-quality values every 10 s
  - 244 harmonic values every 60 s (U orders 1–63, I odd orders 1–25)
- **Read-only:** the collector can only send Modbus function code 03 and only talks to the five released meters (rules of the lab, 13 Nov 2026).
- **EN 50160:** our evaluation is **indicative**, not a compliance statement:
  - the meters sit on internal distribution boards
  - the 10-min values are means of 1-s readings, not IEC 61000-4-30 class A
  - flicker isn't readable over Modbus
- **Not in this repository:** day files and databases (campus data), `sciebo.ini` / `sciebo_sync.ini` (passwords), and the Janitza address list `janitza-default_mappings.csv` (Janitza's file). See [`.gitignore`](.gitignore).

## Quick start

**Collector (lab PC only):** see [`collector/README.md`](collector/README.md) and [`docs/LAB_PC_RUNBOOK.md`](docs/LAB_PC_RUNBOOK.md).

**Tests (laptop):**
```
pip install pytest numpy pandas h5py
python -m pytest collector/tests nilm
```

**Public NILM data:** see [`nilm/README.md`](nilm/README.md).

## Team
- Mayank: NILM models, dashboard design
- Anwar Hosen: coordination, data acquisition
- Kareem Yaseen: requirements, power quality
- Shervin: smart alerts, testing, report

**Supervisors:** Prof. Dr. Michael Freiburg, Prof. Dr. Felix Hackelöer. **Partner:** TH Köln facility management.

The common collector combines ideas from the collector of another case-study team (Janitza address list, read plans) with our own logger. Credit to that team.
