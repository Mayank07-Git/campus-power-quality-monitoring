# Working together on this repo

## First time (each teammate)
```bash
git clone <repo URL> campus-power-quality-monitoring && cd campus-power-quality-monitoring
python3 -m venv .venv && source .venv/bin/activate
pip install -r dashboard/requirements.txt pytest
python -m pytest -q            # all tests must pass before you start
```
Data: sync the sciebo folder *Lab Data for power quality* (read-only share from Anwar). The dashboard: see
dashboard/README.md, or Docker: docs/DOCKER.md.

## Rules
- **Never commit** `sciebo.ini`, `users.json`, `.env`, `*.db`, `*.duckdb`, data, passwords or Ping URLs.
  `.gitignore` blocks the usual ones; check `git status` before every commit.
- One branch per task: `git switch -c kareem/en50160-report`. Merge into `main` by pull request, after the
  tests pass and one teammate has looked at it.
- The lab PC only ever gets code from `main`, installed by Mayank or Anwar (lab-PC runbook).
- The collector stays read-only (Modbus function code 03, five released meters). No change to that without
  Thomas Richter's written OK.
- Short commit messages in English: what changed and why.
