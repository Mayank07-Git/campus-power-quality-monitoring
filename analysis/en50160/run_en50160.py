"""
run_en50160.py - weekly EN 50160 evaluation on the DuckDB file written by ingest.py.

Writes three CSV files to --out:
  en50160_weekly.csv         one row per week, meter, parameter and phase (share inside the limit, verdict)
  en50160_meter_summary.csv  one row per week, meter and parameter (a meter passes only if all 3 phases pass)
  en50160_events.csv         dips / swells / interruptions of 1 s or longer (indicative)
and prints a short overview. The rules are in EN50160_evaluation_rules_v0.2.md.

Usage (Windows: py)
  py en50160\\run_en50160.py --db its.duckdb --out en50160_out
"""
import argparse
import os
import sys

import duckdb

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import en50160_weekly as en  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description="Weekly EN 50160 table from the ingest.py DuckDB file.")
    ap.add_argument("--db", default="its.duckdb")
    ap.add_argument("--out", default="en50160_out")
    a = ap.parse_args(argv)
    if not os.path.exists(a.db):
        sys.exit(f"DuckDB file not found: {a.db} (run ingest.py first)")
    con = duckdb.connect(a.db, read_only=True)
    os.makedirs(a.out, exist_ok=True)
    weekly = en.weekly_table(con)
    summary = en.meter_summary(weekly)
    events = en.event_list(con)
    weekly.to_csv(os.path.join(a.out, "en50160_weekly.csv"), index=False)
    summary.to_csv(os.path.join(a.out, "en50160_meter_summary.csv"), index=False)
    events.to_csv(os.path.join(a.out, "en50160_events.csv"), index=False)
    print(f"weeks: {', '.join(str(w)[:10] for w in sorted(weekly.week_start.unique()))}")
    print("verdicts per meter (parameters):")
    t = summary.pivot_table(index=["week_start", "meter_id"], columns="verdict", values="param",
                            aggfunc="count", fill_value=0)
    print(t.to_string())
    print(f"events (>= 1 s): {len(events)}")
    print(f"CSV files in {os.path.abspath(a.out)}")
    print("NO_DATA = less than 90 % of the week's intervals are valid (a verdict needs a full week).")


if __name__ == "__main__":
    main()
