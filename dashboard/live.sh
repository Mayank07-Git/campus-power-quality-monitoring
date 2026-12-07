#!/bin/bash
# Live dashboard (WSL): sciebo -> DuckDB every 5 min + dashboard on http://127.0.0.1:8050
# Change the three paths if yours are different.
SRC="/mnt/c/Users/maya1/sciebo/Power Quality -group 3-2026_27 winter/Lab Data for power quality"
ANALYSIS="$HOME/ITS_analysis_package"
DB="$ANALYSIS/its.duckdb"
cd "$(dirname "$0")/.."
source .venv/bin/activate
exec python dashboard/live.py --src "$SRC" --db "$DB" --analysis "$ANALYSIS" --every 300
