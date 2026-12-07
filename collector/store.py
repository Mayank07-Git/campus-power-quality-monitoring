"""Day databases of the common collector. Plain Python (sqlite3), no packages.

One file per UTC day: data/common_YYYY-MM-DD.db. Tables:

  samples      every reading, exactly as the meter sent it: one row per meter, plan and time,
               the values packed as 32-bit floats (the meter's own precision, so nothing is lost).
               Which value is where is written in `layouts`.
  layouts      plan, position, short name, Janitza browse path, address, type, unit
  agg_1min     average / minimum / maximum / count per minute   (core, fast, slow values)
  agg_10min    the same per 10 minutes                           (also the harmonics)
  status       history of every connect, outage and error (never overwritten)
  info         text values (meter name, group name)
  latest       the newest value of everything (for a live dashboard)
  meta         collector version, settings

extract.py reads these files and writes CSV for each team.
"""
import datetime as dt
import hashlib
import math
import os
import queue
import shutil
import sqlite3
import struct
import threading
import time

UTC = dt.timezone.utc
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS layouts (layout TEXT, plan TEXT, idx INTEGER, name TEXT, path TEXT,
    address INTEGER, type TEXT, unit TEXT, PRIMARY KEY (layout, idx));
CREATE TABLE IF NOT EXISTS samples (meter TEXT, layout TEXT, ts_ms INTEGER, latency_ms REAL, data BLOB,
    PRIMARY KEY (meter, layout, ts_ms)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS agg_1min (meter TEXT, name TEXT, ts INTEGER, avg REAL, min REAL, max REAL, n INTEGER,
    PRIMARY KEY (meter, name, ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS agg_10min (meter TEXT, name TEXT, ts INTEGER, avg REAL, min REAL, max REAL, n INTEGER,
    PRIMARY KEY (meter, name, ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS status (ts REAL, meter TEXT, event TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS info (meter TEXT, path TEXT, value TEXT, ts REAL, PRIMARY KEY (meter, path));
CREATE TABLE IF NOT EXISTS latest (meter TEXT, name TEXT, ts REAL, value REAL, PRIMARY KEY (meter, name));
"""
NAN = float("nan")


class Plan:
    """A set of values read together at one rate (core, fast, slow, harmonics)."""

    def __init__(self, name, interval_s, entries, agg=("1min", "10min"), raw_can_pause=False, meters=None,
                 connection="main"):
        self.name, self.interval_s, self.entries = name, float(interval_s), entries
        self.agg, self.raw_can_pause = agg, raw_can_pause
        self.connection = connection                         # "main" or "second" (own Modbus connection)
        self.meters = set(meters) if meters else None      # None = all meters; else only these meter IDs
        key = "|".join("%s:%s:%s" % (e["name"], e["addr"], e["fmt"]) for e in entries)
        self.layout = "%s_%s" % (name, hashlib.sha1(key.encode()).hexdigest()[:8])


def day_of(ts):
    return dt.datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d")


def free_gb(folder):
    try:
        return shutil.disk_usage(folder).free / 1e9
    except OSError:
        return 1e9


class DayStore(threading.Thread):
    def __init__(self, folder, plans, meta=None, min_free_gb=5.0, echo=print, clock=time.time):
        threading.Thread.__init__(self, name="store", daemon=True)
        self.folder, self.plans, self.meta = folder, {p.name: p for p in plans}, dict(meta or {})
        self.min_free_gb, self.echo, self.clock = min_free_gb, echo, clock
        os.makedirs(folder, exist_ok=True)
        self.q = queue.Queue(maxsize=200000)
        self.conns = {}                       # day -> connection
        self.buckets = {}                     # (table, meter, name, bucket_ts) -> [sum, min, max, n]
        self.last_ts = {}                     # meter -> newest sample time
        self.latest = {}                      # (meter, name) -> (ts, value)
        self.raw_paused = False
        self.counts = {}                      # (meter, plan) -> rows written
        self.stop_flag = threading.Event()
        self.closed = threading.Event()
        self.error = None

    # ---- called by the reader threads ----
    def put(self, meter, plan, ts, latency_ms, values):
        self.q.put(("sample", meter, plan, ts, latency_ms, values))

    def put_info(self, meter, ts, texts):
        self.q.put(("info", meter, ts, texts))

    def status(self, meter, event, detail=""):
        ts = self.clock()
        self.echo("%s  %-6s %-14s %s" % (dt.datetime.fromtimestamp(ts).strftime("%H:%M:%S"), meter, event, detail))
        self.q.put(("status", meter, ts, event, detail))

    def close(self, timeout=30):
        self.stop_flag.set()
        self.closed.wait(timeout)

    # ---- the writer thread ----
    def conn(self, day):
        c = self.conns.get(day)
        if c is None:
            if len(self.conns) >= 2:
                old = min(self.conns)
                self.conns.pop(old).close()
            c = sqlite3.connect(os.path.join(self.folder, "common_%s.db" % day), timeout=30)
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.executescript(SCHEMA)
            for p in self.plans.values():
                c.executemany("INSERT OR IGNORE INTO layouts VALUES (?,?,?,?,?,?,?,?)",
                              [(p.layout, p.name, i, e["name"], e["path"], e["addr"], e["type"], e.get("unit", ""))
                               for i, e in enumerate(p.entries)])
            meta = dict(self.meta, day_utc=day)
            meta.update({"interval_%s_s" % p.name: str(p.interval_s) for p in self.plans.values()})
            c.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", sorted(meta.items()))
            c.commit()
            self.conns[day] = c
        return c

    def _sample(self, meter, plan_name, ts, latency_ms, values):
        p = self.plans[plan_name]
        if not (p.raw_can_pause and self.raw_paused):
            blob = struct.pack("<%df" % len(values), *values)
            self.conn(day_of(ts)).execute("INSERT OR REPLACE INTO samples VALUES (?,?,?,?,?)",
                                          (meter, p.layout, int(round(ts * 1000)), latency_ms, blob))
            self.counts[(meter, plan_name)] = self.counts.get((meter, plan_name), 0) + 1
        self.last_ts[meter] = max(ts, self.last_ts.get(meter, 0))
        for e, v in zip(p.entries, values):
            if v != v or math.isinf(v):          # NaN = could not be read
                continue
            self.latest[(meter, e["name"])] = (ts, v)
            for table, size in (("agg_1min", 60), ("agg_10min", 600)):
                if table[4:] not in p.agg:
                    continue
                k = (table, meter, e["name"], int(ts // size * size))
                b = self.buckets.get(k)
                if b is None:
                    self.buckets[k] = [v, v, v, 1]
                else:
                    b[0] += v
                    b[1] = min(b[1], v)
                    b[2] = max(b[2], v)
                    b[3] += 1

    def _flush_buckets(self, force=False):
        now = self.clock()
        done = []
        for k in self.buckets:
            table, meter, _name, start = k
            end = start + (60 if table == "agg_1min" else 600)
            newest = self.last_ts.get(meter, 0)
            if force or newest >= end + 2 or now >= end + 120:
                done.append(k)
        rows = {}
        for k in done:
            s, lo, hi, n = self.buckets.pop(k)
            table, meter, name, start = k
            rows.setdefault((day_of(start), table), []).append((meter, name, start, s / n, lo, hi, n))
        for (day, table), r in rows.items():
            self.conn(day).executemany("INSERT OR REPLACE INTO %s VALUES (?,?,?,?,?,?,?)" % table, r)

    def _commit(self, force=False):
        self._flush_buckets(force)
        if self.latest:
            c = self.conn(day_of(self.clock()))
            c.executemany("INSERT OR REPLACE INTO latest VALUES (?,?,?,?)",
                          [(m, n, t, v) for (m, n), (t, v) in self.latest.items()])
        for c in self.conns.values():
            c.commit()
        # close a finished day 15 minutes after midnight, so the upload gets the complete file
        today = day_of(self.clock() - 900)
        open_days = {day_of(k[3]) for k in self.buckets}
        for day in [d for d in self.conns if d < today and d not in open_days]:
            self.conns.pop(day).close()

    def _check_disk(self):
        low = free_gb(self.folder) < self.min_free_gb
        if low != self.raw_paused:
            self.raw_paused = low
            ts = self.clock()
            event = "raw_paused" if low else "raw_resumed"
            self.echo("%s  %-6s %s (free disk %.1f GB)" % (dt.datetime.fromtimestamp(ts).strftime("%H:%M:%S"), "disk", event, free_gb(self.folder)))
            self.conn(day_of(ts)).execute("INSERT INTO status VALUES (?,?,?,?)",
                                          (ts, "disk", event, "1-second values %s" % ("paused" if low else "resumed")))

    def run(self):
        last_commit = last_disk = 0.0
        try:
            self._check_disk()
            while True:
                try:
                    item = self.q.get(timeout=0.5)
                except queue.Empty:
                    item = None
                if item is not None:
                    kind = item[0]
                    if kind == "sample":
                        self._sample(*item[1:])
                    elif kind == "status":
                        _, meter, ts, event, detail = item
                        self.conn(day_of(ts)).execute("INSERT INTO status VALUES (?,?,?,?)", (ts, meter, event, detail))
                    elif kind == "info":
                        _, meter, ts, texts = item
                        self.conn(day_of(ts)).executemany("INSERT OR REPLACE INTO info VALUES (?,?,?,?)",
                                                          [(meter, k, v, ts) for k, v in texts.items()])
                now = time.time()
                if now - last_disk > 60:
                    self._check_disk()
                    last_disk = now
                if now - last_commit > 2:
                    self._commit()
                    last_commit = now
                if self.stop_flag.is_set() and self.q.empty():
                    break
            self._commit(force=True)
        except Exception as exc:                  # keep the reason for campus_collector.py
            self.error = exc
            raise
        finally:
            for c in self.conns.values():
                try:
                    c.commit()
                    c.close()
                except sqlite3.Error:
                    pass
            self.conns.clear()
            self.closed.set()


def unpack(blob):
    return struct.unpack("<%df" % (len(blob) // 4), blob)
