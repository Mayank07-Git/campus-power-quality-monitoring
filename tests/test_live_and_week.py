"""Live power from the 1-s live file, and the EN 50160 table showing the last complete week."""
import datetime as dt
import sqlite3
import struct
import sys
import time
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))

from data import METERS, DataSource, pick_week  # noqa: E402


# ---- week choice --------------------------------------------------------------------------------
def test_running_week_is_not_the_default():
    weeks = ["2026-11-30", "2026-12-07", "2026-12-14"]
    assert pick_week(weeks, dt.date(2026, 12, 16)) == dt.date(2026, 12, 7)
    assert pick_week(weeks, dt.date(2026, 12, 16), "current") == dt.date(2026, 12, 14)


def test_week_counts_as_complete_from_the_next_monday():
    weeks = ["2026-12-07", "2026-12-14"]
    assert pick_week(weeks, dt.date(2026, 12, 20)) == dt.date(2026, 12, 7)   # Sunday: still running
    assert pick_week(weeks, dt.date(2026, 12, 21)) == dt.date(2026, 12, 14)  # Monday: complete


def test_only_a_running_week_is_still_shown():
    assert pick_week(["2026-12-14"], dt.date(2026, 12, 16)) == dt.date(2026, 12, 14)
    assert pick_week([], dt.date(2026, 12, 16)) is None


# ---- live power ---------------------------------------------------------------------------------
def make_live(path, newest_s, watts, seconds=30, created_age_s=5):
    """campus_live.db like collector 1.5.2: layouts + 1-s samples (float32 blobs) + meta."""
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE layouts (layout, plan, idx, name, path, address, type, unit)")
    c.execute("CREATE TABLE samples (meter, layout, ts_ms, latency_ms, data)")
    c.execute("CREATE TABLE meta (key, value)")
    for i, n in enumerate(["p_total_w", "u_l1n_v"]):
        c.execute("INSERT INTO layouts VALUES ('fast_x', 'fast', ?, ?, '', 0, 'float', '')", (i, n))
    for m in METERS:
        for k in range(seconds):
            ts = int((newest_s - k) * 1000)
            w = watts[m] if k < 10 else 0.0                 # older than 10 s: different value, must not count
            c.execute("INSERT INTO samples VALUES (?, 'fast_x', ?, 30, ?)", (m, ts, struct.pack("<2f", w, 230.0)))
    created = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=created_age_s)
    c.execute("INSERT INTO meta VALUES ('live_created_utc', ?)", (created.isoformat(),))
    c.commit()
    c.close()


def test_live_power_is_mean_of_newest_10_s(tmp_path):
    db = tmp_path / "its.duckdb"
    duckdb.connect(str(db)).close()
    live = tmp_path / "campus_live.db"
    now = time.time()
    make_live(live, now - 20, {m: 1000.0 * (i + 1) for i, m in enumerate(METERS)})
    ds = DataSource(str(db), live_path=str(live))
    lp = ds.live_power_kw()
    assert lp["meters"] == 5
    assert abs(lp["kw"] - 15.0) < 1e-6                      # 1+2+3+4+5 kW, the older zeros ignored
    assert abs(lp["ts"].timestamp() - (now - 20)) < 1


def test_no_live_power_without_a_fresh_live_file(tmp_path):
    db = tmp_path / "its.duckdb"
    duckdb.connect(str(db)).close()
    assert DataSource(str(db)).live_power_kw() is None      # no live file configured
    live = tmp_path / "campus_live.db"
    make_live(live, time.time() - 900, {m: 1000.0 for m in METERS}, created_age_s=900)
    assert DataSource(str(db), live_path=str(live)).live_power_kw() is None   # older than 5 min: not live


def test_live_history_bridges_the_gap_between_live_files(tmp_path):
    """Readings of an earlier live file stay available after a newer file no longer contains them."""
    import os
    db = tmp_path / "its.duckdb"
    c = duckdb.connect(str(db))
    c.execute("CREATE TABLE raw (ts_utc TIMESTAMP, meter_id VARCHAR, plan VARCHAR, signal VARCHAR, value DOUBLE)")
    c.close()
    live, now = tmp_path / "campus_live.db", time.time()
    w = {m: 1000.0 for m in METERS}
    make_live(live, now - 60, w)
    os.utime(live, (now - 60, now - 60))
    ds = DataSource(str(db), live_path=str(live))
    v1 = ds.live.version()
    live.unlink()
    make_live(live, now - 5, w)
    assert ds.live.version() != v1
    t0 = dt.datetime.fromtimestamp(now, dt.timezone.utc)
    s = ds.series_1s(["p_total_w"], "R3105", t0 - dt.timedelta(minutes=5), t0)
    assert len(s) == 60 and s["t"].is_monotonic_increasing                # 30 s of each file, nothing twice


def test_chart_back_forward_drag_and_live():
    import app
    last = dt.datetime(2026, 12, 22, 12, 0, tzinfo=app.TZ)
    back = app.next_view_end(None, "ts-back", 1, last)
    assert back.startswith("2026-12-22T11:30:00")
    assert app.next_view_end(back, "ts-back", 1, last).startswith("2026-12-22T11:00:00")
    assert app.next_view_end(back, "ts-fwd", 1, last) is None and app.next_view_end(back, "ts-live", 1, last) is None
    rng = lambda a, b: {"xaxis.range[0]": f"2026-12-22 {a}", "xaxis.range[1]": f"2026-12-22 {b}"}
    assert app.drag_result(rng("10:00:00", "11:01:00"), 1, last).startswith("2026-12-22T11:00:00")
    assert app.drag_result(rng("11:10:00", "12:11:00"), 1, last) == "live"
    assert app.drag_result(rng("10:00:00", "10:20:00"), 1, last) == "hold"
    assert app.drag_result({"autosize": True}, 1, last) is None and app.drag_result(None, 1, last) is None
