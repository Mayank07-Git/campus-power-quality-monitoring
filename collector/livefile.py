"""Live file and history file for anyone who wants the data without DuckDB (plain SQLite files).

campus_live.db      every live_every_s (60 s): the last live_minutes (15) of the 1-s / 60-s readings, plus
             `meters_now` (per meter: newest reading, its age, online). 1-s current harmonics are left
             out (too big for a file sent every minute); their newest values are in `latest`.
campus_history.db.gz  every history_every_min (60 min): the last history_days (7) of 10-min values:
             agg_10min (meter, name, ts, avg, min, max, n) without harmonics, and harm_10min
             (meter, spectrum, ts, n, avg as a JSON list by harmonic order). Gzipped, a few MB.

Live file: a small copy of the last minutes, written and uploaded every minute (since v1.1.0).

The day files (common_YYYY-MM-DD.db) are big and go to sciebo once an hour. For a dashboard that is
close to live, the collector also writes data/live/campus_live.db every `live_every_s` seconds (default 60):

  - the last `live_minutes` (default 15) of every reading (1 s, 10 s, 60 s), same tables and the same
    packed format as the day files (samples + layouts), plus `latest`, `info`, the last status lines
    and `meta` (with live_created_utc)
  - about 1-2 MB for five meters

and, if sciebo is set up, uploads it as campus_live.db into the same sciebo folder (it replaces the previous
one). ingest.py ignores it (only common_*.db are loaded); dashboard/live.py reads it.
Plain Python. Reads the day files read-only, never touches the meters.
"""
import datetime as dt
import gzip
import json
import os
import re
import shutil
import sqlite3
import threading
import time

from janitza_map import canonical
from store import SCHEMA, day_of


IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")   # meter addresses stay on the lab PC
METERS_NOW = "CREATE TABLE IF NOT EXISTS meters_now (meter TEXT PRIMARY KEY, newest_utc TEXT, age_s REAL, online INTEGER);"


def build_live(data_folder, out_path, minutes=15, clock=time.time, skip_plans=("iharm",)):
    """Copy the last `minutes` of the day file(s) into a fresh SQLite file. Returns (path, n_samples)."""
    now = clock()
    since_ms = int((now - minutes * 60) * 1000)
    days = sorted({day_of(now - minutes * 60), day_of(now)})
    tmp = out_path + ".part"
    if os.path.exists(tmp):
        os.remove(tmp)
    dst = sqlite3.connect(tmp)
    dst.executescript(SCHEMA)
    n = 0
    for day in days:
        src_path = os.path.join(data_folder, "common_%s.db" % day)
        if not os.path.exists(src_path):
            continue
        src = sqlite3.connect("file:%s?mode=ro" % os.path.abspath(src_path).replace("\\", "/"), uri=True, timeout=10)
        try:
            dst.executemany("INSERT OR IGNORE INTO layouts VALUES (?,?,?,?,?,?,?,?)", src.execute("SELECT * FROM layouts"))
            skip = [r[0] for r in src.execute("SELECT DISTINCT layout FROM layouts WHERE plan IN (%s)"
                                              % ",".join("?" * len(skip_plans)), list(skip_plans))] if skip_plans else []
            rows = [r for r in src.execute("SELECT * FROM samples WHERE ts_ms >= ?", (since_ms,)) if r[1] not in skip]
            dst.executemany("INSERT OR REPLACE INTO samples VALUES (?,?,?,?,?)", rows)
            n += len(rows)
            dst.executemany("INSERT OR REPLACE INTO latest VALUES (?,?,?,?)", src.execute("SELECT * FROM latest"))
            dst.executemany("INSERT OR REPLACE INTO info VALUES (?,?,?,?)", src.execute("SELECT * FROM info"))
            dst.executemany("INSERT INTO status VALUES (?,?,?,?)",
                            ((ts, m, e, IP_RE.sub("<meter>", d or "")) for ts, m, e, d in src.execute(
                                "SELECT * FROM (SELECT * FROM status ORDER BY ts DESC LIMIT 30) ORDER BY ts")))
            dst.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", src.execute("SELECT * FROM meta"))
        finally:
            src.close()
    created = dt.datetime.fromtimestamp(now, dt.timezone.utc).isoformat(timespec="seconds")
    dst.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)",
                    [("live_created_utc", created), ("live_minutes", str(minutes)), ("live_samples", str(n))])
    # meters_now: is every meter delivering? (newest reading, age in s, last online/offline event)
    dst.execute(METERS_NOW)
    state = {}
    for _ts, meter, event in dst.execute("SELECT ts, meter, event FROM status WHERE event IN ('online','offline') ORDER BY ts"):
        state[meter] = event == "online"
    for meter, newest in dst.execute("SELECT meter, max(ts_ms) FROM samples GROUP BY meter").fetchall():
        age = now - newest / 1000
        dst.execute("INSERT OR REPLACE INTO meters_now VALUES (?,?,?,?)",
                    (meter, dt.datetime.fromtimestamp(newest / 1000, dt.timezone.utc).isoformat(timespec="seconds"),
                     round(age, 1), int(state.get(meter, True) and age < 30)))
    dst.commit()
    dst.close()
    os.replace(tmp, out_path)
    return out_path, n


HARM = re.compile(r"^(u_l[123]n|i_(?:l[123]|n))_h(\d\d)_[va]$")


def build_history(data_folder, out_gz, days=7, clock=time.time):
    """Last `days` of 10-min values from the day files on this PC -> campus_history.db.gz. Returns (path, rows)."""
    now = clock()
    since = int(now - days * 86400)
    tmp_db = out_gz + ".db.part"
    if os.path.exists(tmp_db):
        os.remove(tmp_db)
    dst = sqlite3.connect(tmp_db)
    dst.executescript("""
CREATE TABLE agg_10min (meter TEXT, name TEXT, ts INTEGER, avg REAL, min REAL, max REAL, n INTEGER);
CREATE TABLE harm_10min (meter TEXT, spectrum TEXT, ts INTEGER, n INTEGER, avg TEXT);
CREATE TABLE info (meter TEXT, path TEXT, value TEXT, ts REAL);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
""")
    n = 0
    for name in sorted(os.listdir(data_folder)):
        if not (name.startswith("common_") and name.endswith(".db")):
            continue
        day = name[len("common_"):-3]
        if day < dt.datetime.fromtimestamp(since, dt.timezone.utc).strftime("%Y-%m-%d"):
            continue
        src = sqlite3.connect("file:%s?mode=ro" % os.path.abspath(os.path.join(data_folder, name)).replace("\\", "/"),
                              uri=True, timeout=10)
        try:
            spectra = {}
            for meter, vname, ts, avg, mn, mx, cnt in src.execute(
                    "SELECT meter, name, ts, avg, min, max, n FROM agg_10min WHERE ts >= ?", (since,)):
                vname = canonical(vname)                # old (v1.0.0-1.0.2) harmonic names -> by order
                m = HARM.match(vname)
                if m:
                    key = (meter, m.group(1), ts)
                    sp = spectra.setdefault(key, {"n": cnt, "v": {}})
                    sp["v"][int(m.group(2))] = avg
                else:
                    dst.execute("INSERT INTO agg_10min VALUES (?,?,?,?,?,?,?)", (meter, vname, ts, avg, mn, mx, cnt))
                    n += 1
            for (meter, spec, ts), sp in spectra.items():
                top = max(sp["v"])
                vals = [None if sp["v"].get(k) is None else round(sp["v"][k], 5) for k in range(1, top + 1)]
                dst.execute("INSERT INTO harm_10min VALUES (?,?,?,?,?)", (meter, spec, ts, sp["n"], json.dumps(vals)))
                n += 1
            dst.executemany("INSERT INTO info VALUES (?,?,?,?)", src.execute("SELECT * FROM info"))
        finally:
            src.close()
    dst.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", [
        ("history_created_utc", dt.datetime.fromtimestamp(now, dt.timezone.utc).isoformat(timespec="seconds")),
        ("history_days", str(days)),
        ("harm_10min", "avg = JSON list, position 0 = order 1 (50 Hz), position k = order k+1; "
                       "current spectra have only odd orders, even positions are null")])
    dst.execute("CREATE INDEX a_idx ON agg_10min (meter, name, ts)")
    dst.commit()
    dst.close()
    with open(tmp_db, "rb") as f, gzip.open(out_gz + ".part", "wb", compresslevel=6) as g:
        shutil.copyfileobj(f, g)
    os.remove(tmp_db)
    os.replace(out_gz + ".part", out_gz)
    return out_gz, n


def build_live_csv(data_folder, out_csv, minutes=60, clock=time.time):
    """campus_live_1min.csv: 1-minute averages of the last `minutes`, one row per meter and minute, one column
    per value (our names), for Excel or any tool. Returns (path, rows)."""
    import csv
    from berlin_time import to_berlin
    now = clock()
    since = int(now - minutes * 60)
    days = sorted({day_of(since), day_of(now)})
    rows, cols = {}, []
    for day in days:
        path = os.path.join(data_folder, "common_%s.db" % day)
        if not os.path.exists(path):
            continue
        src = sqlite3.connect("file:%s?mode=ro" % os.path.abspath(path).replace("\\", "/"), uri=True, timeout=10)
        try:
            for (name,) in src.execute("SELECT name FROM layouts WHERE plan IN ('core', 'fast', 'slow', 'extra') "
                                       "GROUP BY name ORDER BY min(plan), min(idx)"):
                if name not in cols:
                    cols.append(name)
            for meter, name, ts, avg in src.execute("SELECT meter, name, ts, avg FROM agg_1min WHERE ts >= ?", (since,)):
                rows.setdefault((ts, meter), {})[name] = avg
        finally:
            src.close()
    cols = [c for c in cols if any(c in r for r in rows.values())]
    tmp = out_csv + ".part"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["meter", "ts_utc", "time_utc", "time_berlin"] + cols)
        for (ts, meter) in sorted(rows):
            t = dt.datetime.fromtimestamp(ts, dt.timezone.utc)
            r = rows[(ts, meter)]
            w.writerow([meter, ts, t.strftime("%Y-%m-%d %H:%M"), to_berlin(t).strftime("%Y-%m-%d %H:%M")]
                       + ["" if r.get(c) is None else "%.7g" % r[c] for c in cols])
    os.replace(tmp, out_csv)
    return out_csv, len(rows)


class HistoryWriter(threading.Thread):
    """Every `every_s` seconds: build campus_history.db.gz; upload it if a WebDav client is given."""

    def __init__(self, data_folder, status, stop, every_s=3600, days=7, dav=None, clock=time.time):
        threading.Thread.__init__(self, name="history", daemon=True)
        self.folder, self.status, self.stop = data_folder, status, stop
        self.every_s, self.days, self.dav, self.clock = every_s, days, dav, clock
        self.out = os.path.join(data_folder, "live", "campus_history.db.gz")
        os.makedirs(os.path.dirname(self.out), exist_ok=True)
        self.failing = False

    def run_once(self):
        path, n = build_history(self.folder, self.out, self.days, self.clock)
        if self.dav is not None:
            self.dav.put(path, "campus_history.db.gz")
        return n

    def run(self):
        wait = 120.0                                    # first one 2 minutes after the start
        while not self.stop.wait(wait):
            wait = self.every_s
            try:
                self.run_once()
                if self.failing:
                    self.status("live", "history_resumed", "campus_history.db.gz written")
                    self.failing = False
            except Exception as exc:                    # never stop the collector because of this file
                if not self.failing:
                    self.status("live", "history_failed", "%s: %s" % (type(exc).__name__, exc))
                    self.failing = True


class LiveWriter(threading.Thread):
    """Every `every_s` seconds: build campus_live.db; upload it if a WebDav client is given."""

    def __init__(self, data_folder, status, stop, every_s=60, minutes=15, dav=None, clock=time.time,
                 csv_minutes=60, heartbeat=None):
        threading.Thread.__init__(self, name="live", daemon=True)
        self.heartbeat = heartbeat              # heartbeat.Heartbeat: alive signal after each upload round (v1.5.2)
        self.folder, self.status, self.stop = data_folder, status, stop
        self.every_s, self.minutes, self.dav, self.clock = every_s, minutes, dav, clock
        self.csv_minutes = csv_minutes          # campus_live_1min.csv: last N minutes of 1-min values; 0 = off
        self.out_dir = os.path.join(data_folder, "live")
        os.makedirs(self.out_dir, exist_ok=True)
        self.out = os.path.join(self.out_dir, "campus_live.db")
        self.failing = False
        self.rounds = 0

    def run_once(self):
        path, n = build_live(self.folder, self.out, self.minutes, self.clock)
        if self.dav is not None:
            self.dav.put(path, "campus_live.db")
        if self.csv_minutes:
            cpath, _ = build_live_csv(self.folder, os.path.join(self.out_dir, "campus_live_1min.csv"), self.csv_minutes, self.clock)
            if self.dav is not None:
                self.dav.put(cpath, "campus_live_1min.csv")
        if self.dav is not None and self.heartbeat is not None:
            self.heartbeat.after_upload(path)   # only reached when both uploads worked (put raises otherwise)
        self.rounds += 1
        return n

    def run(self):
        while not self.stop.wait(self.every_s):
            try:
                self.run_once()
                if self.failing:
                    self.status("live", "live_resumed", "campus_live.db written%s" % (" and uploaded" if self.dav else ""))
                    self.failing = False
            except Exception as exc:                     # never stop the collector because of the live file
                if not self.failing:
                    self.status("live", "live_failed", "%s: %s" % (type(exc).__name__, exc))
                    self.failing = True
