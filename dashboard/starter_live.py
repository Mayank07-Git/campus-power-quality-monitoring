"""Starter live dashboard for all groups: reads the collector's files from the synced sciebo folder.

Common step for every group (read-only, nothing is written to sciebo or the meters):
  campus_live.db         -> "now" values and online state per meter (updated every ~60 s)
  campus_live_1min.csv   -> 1-minute averages of the last 60 min
  campus_history.db.gz   -> 10-minute values of the last 7 days (updated every ~60 min)

Install once:   pip install streamlit pandas plotly   (Streamlit 1.40 or newer)
Start:          streamlit run starter_live.py -- --folder "C:/Users/<you>/sciebo/Lab Data for power quality"
Then open http://localhost:8501 . The page reloads the data every 60 s.

Each group copies this file and builds its own pages on top (EN 50160, NILM, forecasting ...).
"""
import argparse
import gzip
import os
import shutil
import sqlite3
import sys
import tempfile
import time

import pandas as pd


# ---------------------------------------------------------------- data access (no Streamlit here, reusable)
def _copy(src):
    """Work on a private copy: the sync client may replace the file while we read it."""
    fd, tmp = tempfile.mkstemp(suffix=os.path.basename(src))
    os.close(fd)
    shutil.copyfile(src, tmp)
    return tmp


def read_live(folder):
    """-> (meters_now, latest, created_utc) from campus_live.db."""
    tmp = _copy(os.path.join(folder, "campus_live.db"))
    try:
        con = sqlite3.connect(tmp)
        now = pd.read_sql("SELECT meter, newest_utc, age_s, online FROM meters_now", con)
        latest = pd.read_sql("SELECT meter, name, ts, value FROM latest", con)
        meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
        con.close()
    finally:
        os.remove(tmp)
    return now, latest, meta.get("live_created_utc", "")


def read_last_hour(folder):
    """-> 1-minute averages of the last 60 min (one row per meter and minute), time in Berlin time."""
    df = pd.read_csv(os.path.join(folder, "campus_live_1min.csv"))
    df["time"] = pd.to_datetime(df["time_berlin"])
    return df


def read_week(folder, names):
    """-> 10-minute averages of the last 7 days for the given value names (long format)."""
    src = os.path.join(folder, "campus_history.db.gz")
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        with gzip.open(src, "rb") as f, open(tmp, "wb") as out:
            shutil.copyfileobj(f, out)
        con = sqlite3.connect(tmp)
        q = "SELECT meter, name, ts, avg FROM agg_10min WHERE name IN (%s)" % ",".join("?" * len(names))
        df = pd.read_sql(q, con, params=list(names))
        con.close()
    finally:
        os.remove(tmp)
    df["time"] = pd.to_datetime(df.ts, unit="s", utc=True).dt.tz_convert("Europe/Berlin")
    return df


def file_ages(folder):
    """Minutes since each file was last changed on this laptop (= synced from sciebo)."""
    out = {}
    for f in ("campus_live.db", "campus_live_1min.csv", "campus_history.db.gz"):
        p = os.path.join(folder, f)
        out[f] = round((time.time() - os.path.getmtime(p)) / 60, 1) if os.path.exists(p) else None
    return out


# ---------------------------------------------------------------- page
def page(folder):
    import plotly.express as px
    import streamlit as st

    st.set_page_config(page_title="ITS campus power – live", layout="wide")
    st.title("ITS campus power – live")

    try:
        now, latest, created = read_live(folder)
    except Exception as exc:
        st.error("campus_live.db not readable in %s: %s" % (folder, exc))
        st.stop()

    ages = file_ages(folder)
    st.caption("Live file built %s UTC · file ages on this laptop (min): %s" % (created[:19], ages))

    # 1) online state + newest power per meter
    p = latest[latest.name == "p_total_w"].set_index("meter")["value"] / 1000
    cols = st.columns(len(now))
    for col, (_, r) in zip(cols, now.iterrows()):
        col.metric(r.meter, "%.1f kW" % p.get(r.meter, float("nan")),
                   "online" if r.online == 1 else "OFFLINE (%.0f s)" % r.age_s,
                   delta_color="normal" if r.online == 1 else "inverse")

    # 2) last hour, 1-min averages
    hour = read_last_hour(folder)
    names = [c for c in hour.columns if c not in ("meter", "ts_utc", "time_utc", "time_berlin", "time")]
    value = st.selectbox("Value (last 60 min, 1-min averages)", names,
                         index=names.index("p_total_w") if "p_total_w" in names else 0)
    st.plotly_chart(px.line(hour, x="time", y=value, color="meter"), width="stretch")

    # 3) last 7 days, 10-min averages
    week = read_week(folder, ["p_total_w", "thd_u_l1_pct"])
    for name in ("p_total_w", "thd_u_l1_pct"):
        st.plotly_chart(px.line(week[week.name == name], x="time", y="avg", color="meter",
                                title=name + " – last 7 days (10-min averages)"), width="stretch")

    time.sleep(60)          # reload every minute
    st.rerun()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder", required=True, help="the synced sciebo folder 'Lab Data for power quality'")
    a = ap.parse_args(argv)
    page(a.folder)


if __name__ == "__main__":
    main(sys.argv[1:])
