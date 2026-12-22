"""Read-only data access for the dashboard (DuckDB file written by analysis/ingest/ingest.py).

Every function opens a short read-only connection, so the dashboard never blocks update.sh /
update.bat. Times in the database are naive UTC; everything returned here is Europe/Berlin.

Slow results (EN 50160 tables, health report) are never computed inside a page request: one
background thread computes each of them, pages show the last result (or "being prepared").
Optional limits per connection (useful on a Raspberry Pi):
  ITS_DUCKDB_MEMORY=3GB   ITS_DUCKDB_THREADS=2
"""
from __future__ import annotations

import datetime as dt
import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import pandas as pd

TZ = ZoneInfo("Europe/Berlin")
UTC = dt.timezone.utc
METERS = ["R2115", "R2239", "R3105", "R3214", "R3236"]
JANITZA = {"R2115": "UMG 2.115", "R2239": "UMG 2.239", "R3105": "UMG 3.105", "R3214": "UMG 3.214", "R3236": "UMG 3.236"}
UN = 230.0
# EN 50160 limits for single voltage harmonics, % of the fundamental (orders 2-25)
HARMONIC_LIMITS = {2: 2, 3: 5, 4: 1, 5: 6, 6: 0.5, 7: 5, 8: 0.5, 9: 1.5, 10: 0.5, 11: 3.5, 12: 0.5, 13: 3,
                   14: 0.5, 15: 0.5, 16: 0.5, 17: 2, 18: 0.5, 19: 1.5, 20: 0.5, 21: 0.5, 22: 0.5, 23: 1.5,
                   24: 0.5, 25: 1.5}


class _Pending:
    """Returned for a slow result that is still being computed in the background."""

    def __repr__(self):
        return "PENDING"

    def __bool__(self):
        return False


PENDING = _Pending()


def _duckdb_config() -> dict:
    cfg = {}
    if os.environ.get("ITS_DUCKDB_MEMORY"):
        cfg["memory_limit"] = os.environ["ITS_DUCKDB_MEMORY"]
    if os.environ.get("ITS_DUCKDB_THREADS"):
        cfg["threads"] = int(os.environ["ITS_DUCKDB_THREADS"])
    return cfg


def pick_week(week_starts, today: dt.date, which: str = "complete") -> dt.date | None:
    """Week (its Monday) to show in the EN 50160 table.
    complete: the newest week that has fully ended before `today` (a running week can never reach the 90 % coverage
    a verdict needs, so it would show NO_DATA); the newest week if none has ended yet.  current: the newest week."""
    ws = sorted({pd.Timestamp(w).date() for w in week_starts})
    if not ws:
        return None
    if which == "current":
        return ws[-1]
    done = [w for w in ws if w + dt.timedelta(days=7) <= today]
    return done[-1] if done else ws[-1]


class LiveFile:
    """campus_live.db written by the collector (v1.1.0+) every minute: the last ~15 min of all readings.
    Synced by the sciebo client into the same folder as the day files. Read with sqlite3 (small file)."""

    FRESH_S = 300                                     # older than 5 min = not live any more

    def __init__(self, path: str | None):
        self.path = str(Path(path).expanduser()) if path else None
        self._mtime = None
        self.df = pd.DataFrame(columns=["meter_id", "plan", "ts_utc", "signal", "value"])
        self.created = None
        self.hist: dict[str, pd.DataFrame] = {}       # meter -> 1-s readings seen since the start, last HIST_H hours
        self._lock = threading.Lock()

    HIST_H = 3                                        # bridges the time between the hourly files and the live file (~15 min)

    def _remember(self) -> None:
        """Keep the 1-s readings of earlier live files: the hourly files arrive up to an hour later, so without this
        the 1-h chart has a hole between the last hourly file and the ~15 minutes of the live file."""
        f = self.df[self.df["plan"] == "fast"]
        for m, g in f.groupby("meter_id"):
            wide = g.pivot_table(index="ts_utc", columns="signal", values="value", aggfunc="last").astype("float32")
            old = self.hist.get(m)
            if old is not None:
                old = old[(old.index < wide.index[0]) & (old.index >= wide.index[-1] - pd.Timedelta(hours=self.HIST_H))]
                wide = pd.concat([old, wide]) if len(old) else wide
            self.hist[m] = wide

    def history(self, meter: str, signals, start, end) -> pd.DataFrame:
        """ts_utc, signal, value of one meter from the remembered readings (start/end: naive UTC)."""
        w = self.hist.get(meter)
        cols = [x for x in signals if w is not None and x in w.columns]
        if not cols:
            return pd.DataFrame(columns=["ts_utc", "signal", "value"])
        w = w.loc[(w.index >= start) & (w.index < end), cols]
        return w.rename_axis("ts_utc").reset_index().melt("ts_utc", var_name="signal", value_name="value").dropna()

    def version(self):
        """Changes whenever a new live file was read."""
        self.load()
        return self._mtime

    def load(self) -> pd.DataFrame:
        with self._lock:                              # several viewers at once: read a new file only once
            return self._load()

    def _load(self) -> pd.DataFrame:
        if not self.path or not os.path.exists(self.path):
            return self.df
        m = os.path.getmtime(self.path)
        if m == self._mtime:
            return self.df
        tmp = os.path.join(tempfile.gettempdir(), "cpm_live_copy.db")
        try:
            shutil.copyfile(self.path, tmp)           # the sciebo client may replace the file at any moment
            c = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
            lay = {}
            for layout, plan, idx, name in c.execute("SELECT layout, plan, idx, name FROM layouts ORDER BY layout, idx"):
                lay.setdefault(layout, (plan, []))[1].append(name)
            rows = []
            for meter, layout, ts_ms, blob in c.execute("SELECT meter, layout, ts_ms, data FROM samples"):
                if layout not in lay:
                    continue
                plan, names = lay[layout]
                vals = struct.unpack("<%df" % (len(blob) // 4), blob)
                ts = pd.Timestamp(ts_ms, unit="ms")
                rows.extend((meter, plan, ts, n, v) for n, v in zip(names, vals) if v == v)
            meta = dict(c.execute("SELECT key, value FROM meta"))
            c.close()
        except (sqlite3.Error, OSError):
            return self.df                            # half-synced file: keep the previous one
        self.df = pd.DataFrame(rows, columns=["meter_id", "plan", "ts_utc", "signal", "value"])
        self.created = pd.Timestamp(meta.get("live_created_utc")).tz_convert(TZ) if meta.get("live_created_utc") else None
        self._mtime = m
        self._remember()
        return self.df

    def fresh(self) -> pd.DataFrame:
        df = self.load()
        if df.empty or self.created is None:
            return df.iloc[0:0]
        if (pd.Timestamp.now(tz=TZ) - self.created).total_seconds() > self.FRESH_S:
            return df.iloc[0:0]
        return df


class DataSource:
    def __init__(self, db_path: str, analysis_dir: str | None = None, live_path: str | None = None):
        self.db_path = str(Path(db_path).expanduser())
        self.analysis_dir = Path(analysis_dir).expanduser() if analysis_dir else None
        self._cache: dict = {}
        self._locks: dict = {}
        self._locks_guard = threading.Lock()
        self._heavy: dict = {}                        # key -> (time, value): slow results
        self._heavy_running: set = set()
        self._heavy_failed: dict = {}                 # key -> time of the last failure
        self._heavy_lock = threading.Lock()
        self.live = LiveFile(live_path)

    # ---- basics -----------------------------------------------------------------------------
    def con(self):
        cfg = _duckdb_config()
        for attempt in range(3):                      # the updater may hold the write lock for a moment
            try:
                return duckdb.connect(self.db_path, read_only=True, config=cfg)
            except duckdb.IOException:
                if attempt == 2:
                    raise
                time.sleep(1)

    def q(self, sql: str, params=None) -> pd.DataFrame:
        c = self.con()
        try:
            return c.execute(sql, params or []).df()
        finally:
            c.close()

    def _lock_for(self, key) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(key, threading.Lock())

    def cached(self, key, fn, ttl=60):
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        with self._lock_for(key):                     # one computation per key; other requests wait for it
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1]
            try:
                val = fn()
            except duckdb.IOException:
                if hit:                               # database busy (update running): show the last result
                    return hit[1]
                raise
            self._cache[key] = (time.time(), val)
            return val

    def heavy(self, key, fn, ttl=1800, retry_after=300, wait=0.0):
        """A slow result: never computed in the caller's thread.

        Returns the newest result, also while a fresh one is being computed after `ttl`,
        or PENDING when there is none yet. At most one background thread per key.
        `wait`: seconds to wait for a first result (holds no database connection while waiting)."""
        now = time.time()
        with self._heavy_lock:
            hit = self._heavy.get(key)
            stale = hit is None or now - hit[0] >= ttl
            failed_recently = now - self._heavy_failed.get(key, 0) < retry_after
            if stale and key not in self._heavy_running and not failed_recently:
                self._heavy_running.add(key)
                threading.Thread(target=self._run_heavy, args=(key, fn), name=f"heavy-{key}", daemon=True).start()
        if hit:
            return hit[1]
        deadline = time.time() + wait
        while time.time() < deadline and self.pending(key):
            time.sleep(0.05)
        with self._heavy_lock:
            hit = self._heavy.get(key)
        return hit[1] if hit else PENDING

    def _run_heavy(self, key, fn):
        try:
            for attempt in range(3):
                try:
                    val = fn()
                    break
                except duckdb.IOException:            # update writing: try again a little later
                    if attempt == 2:
                        raise
                    time.sleep(20)
            with self._heavy_lock:
                self._heavy[key] = (time.time(), val)
                self._heavy_failed.pop(key, None)
        except Exception as exc:                      # never kill the dashboard; show the error in the log
            print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {key} failed: {type(exc).__name__}: {exc}",
                  file=sys.stderr, flush=True)
            with self._heavy_lock:
                self._heavy_failed[key] = time.time()
        finally:
            with self._heavy_lock:
                self._heavy_running.discard(key)

    def heavy_age(self, key) -> float:
        """Seconds since the slow result `key` was last computed (inf if never)."""
        with self._heavy_lock:
            hit = self._heavy.get(key)
        return time.time() - hit[0] if hit else float("inf")

    def pending(self, key=None) -> bool:
        """True while the slow result `key` (any, if None) is being computed."""
        with self._heavy_lock:
            return bool(self._heavy_running) if key is None else key in self._heavy_running

    def clear(self):
        """Called by live.py after new data was loaded. Slow results stay until their ttl runs out."""
        self._cache.clear()

    @staticmethod
    def to_local(s: pd.Series) -> pd.Series:
        return pd.to_datetime(s).dt.tz_localize("UTC").dt.tz_convert(TZ)

    @staticmethod
    def utc_naive(t: dt.datetime) -> dt.datetime:
        return t.astimezone(UTC).replace(tzinfo=None)

    # ---- state ------------------------------------------------------------------------------
    def live_last(self):
        lv = self.live.fresh()
        if lv.empty:
            return None
        return pd.Timestamp(lv["ts_utc"].max()).tz_localize("UTC").tz_convert(TZ).to_pydatetime()

    def last_time(self) -> dt.datetime | None:
        db_last = self.db_last_time()
        lv = self.live_last()
        if lv and (db_last is None or lv > db_last):
            return lv
        return db_last

    def db_last_time(self) -> dt.datetime | None:
        def f():
            r = self.q("SELECT max(ts_utc) AS t FROM readings")
            t = r["t"].iloc[0]
            return None if pd.isna(t) else pd.Timestamp(t).tz_localize("UTC").tz_convert(TZ).to_pydatetime()
        return self.cached("last_time", f)

    def meter_names(self) -> dict:
        def f():
            df = self.q("""SELECT meter_id, value FROM meter_info WHERE path LIKE '%Group1/Name'
                           QUALIFY row_number() OVER (PARTITION BY meter_id ORDER BY ts_utc DESC) = 1""")
            return dict(zip(df.meter_id, df.value))
        return self.cached("names", f, 600)

    def last_seen(self) -> pd.DataFrame:
        df = self.q("SELECT meter_id, max(ts_utc) AS t FROM readings WHERE plan = 'fast' GROUP BY 1")
        lv = self.live.fresh()
        if not lv.empty:
            df = pd.concat([df, lv[lv.plan == "fast"].groupby("meter_id")["ts_utc"].max().rename("t").reset_index()])
            df = df.groupby("meter_id", as_index=False)["t"].max()
        df["t"] = self.to_local(df["t"])
        return df.set_index("meter_id")

    def live_power_kw(self, seconds: int = 10) -> dict | None:
        """Total active power of the five meters from the live file only (in memory, never DuckDB), so it is cheap
        enough for a 10-s page refresh. Per meter: mean of its newest `seconds` of 1-s p_total_w values.
        Returns {"kw", "meters", "ts"} (ts = newest reading, local time) or None without a fresh live file."""
        lv = self.live.fresh()
        if lv.empty:
            return None
        p = lv[lv["signal"] == "p_total_w"]
        if p.empty:
            return None
        last = p.groupby("meter_id")["ts_utc"].transform("max")
        per = p[p["ts_utc"] > last - pd.Timedelta(seconds=seconds)].groupby("meter_id")["value"].mean()
        ts = pd.Timestamp(lv["ts_utc"].max()).tz_localize("UTC").tz_convert(TZ)
        return {"kw": float(per.sum()) / 1000.0, "meters": int(len(per)), "ts": ts}

    # ---- latest values ----------------------------------------------------------------------
    def latest_minute(self) -> pd.DataFrame:
        """Last complete 1-min average of every signal, per meter (wide: meter x signal)."""
        def f():
            df = self.q("""SELECT meter_id, signal, avg FROM agg WHERE rate = '1min'
                           AND ts_utc >= (SELECT max(ts_utc) FROM agg WHERE rate = '1min') - INTERVAL 3 MINUTE
                           QUALIFY row_number() OVER (PARTITION BY meter_id, signal ORDER BY ts_utc DESC) = 1""")
            return df.pivot(index="meter_id", columns="signal", values="avg")
        wide = self.cached("latest_min", f, 30)
        lv = self.live.fresh()
        if lv.empty:
            return wide
        # live: mean of the last 60 s of each signal (1-s values), newest value for 10-s / 60-s values
        last = lv.groupby("meter_id")["ts_utc"].transform("max")
        recent = lv[lv["ts_utc"] > last - pd.Timedelta(seconds=60)]
        live_wide = recent.groupby(["meter_id", "signal"])["value"].mean().unstack()
        return live_wide.combine_first(wide)

    # ---- time series ------------------------------------------------------------------------
    def series_1min(self, signals, meters, start: dt.datetime, end: dt.datetime) -> pd.DataFrame:
        df = self.q("""SELECT meter_id, ts_utc, signal, avg, min, max FROM agg
                       WHERE rate = '1min' AND signal IN (SELECT unnest(?)) AND meter_id IN (SELECT unnest(?))
                       AND ts_utc >= ? AND ts_utc < ? ORDER BY ts_utc""",
                    [list(signals), list(meters), self.utc_naive(start), self.utc_naive(end)])
        if not self.live.fresh().empty:
            after = df.groupby("meter_id")["ts_utc"].max().to_dict() if len(df) else {}
            tail = self.live_1min(signals, meters, after)
            tail = tail[(tail.ts_utc >= self.utc_naive(start)) & (tail.ts_utc < self.utc_naive(end))]
            if len(tail):
                df = pd.concat([df, tail], ignore_index=True)
        df["t"] = self.to_local(df["ts_utc"])
        return df

    def series_10min(self, signals, meters, start, end) -> pd.DataFrame:
        df = self.q("""SELECT meter_id, ts_utc, signal, avg, min, max FROM agg
                       WHERE rate = '10min' AND signal IN (SELECT unnest(?)) AND meter_id IN (SELECT unnest(?))
                       AND ts_utc >= ? AND ts_utc < ? ORDER BY ts_utc""",
                    [list(signals), list(meters), self.utc_naive(start), self.utc_naive(end)])
        df["t"] = self.to_local(df["ts_utc"])
        return df

    def series_1s(self, signals, meter, start, end) -> pd.DataFrame:
        df = self.q("""SELECT ts_utc, signal, value FROM raw
                       WHERE plan = 'fast' AND meter_id = ? AND signal IN (SELECT unnest(?))
                       AND ts_utc >= ? AND ts_utc < ? ORDER BY ts_utc""",
                    [meter, list(signals), self.utc_naive(start), self.utc_naive(end)])
        if not self.live.fresh().empty:
            add = self.live.history(meter, signals, pd.Timestamp(self.utc_naive(start)), pd.Timestamp(self.utc_naive(end)))
            if len(add):
                df = pd.concat([df, add]).drop_duplicates(["ts_utc", "signal"]).sort_values("ts_utc")
        df["t"] = self.to_local(df["ts_utc"])
        return df

    # ---- daily NILM analysis, maintenance, energy KPIs --------------------------------------
    def recorded_days(self) -> list[dt.date]:
        """Local days with 1-s data that are over (1 h of margin for the last hourly file)."""
        def f():
            last = self.db_last_time()
            if last is None:
                return []
            r = self.q("SELECT DISTINCT date_trunc('hour', ts_utc) AS h FROM raw WHERE plan = 'fast' AND signal = 'p_l1_w'")
            days = set(self.to_local(r["h"]).dt.date) if len(r) else set()
            return sorted(d for d in days if (last - dt.timedelta(hours=1)).date() > d)
        return self.cached("recorded_days", f, ttl=1800)

    def seconds_of_day(self, meter: str, day: dt.date) -> pd.DataFrame:
        """All signals the NILM needs, one row per second, index = local time without zone."""
        import devices as dv
        a = self.utc_naive(dt.datetime.combine(day, dt.time(0), TZ))
        b = self.utc_naive(dt.datetime.combine(day + dt.timedelta(days=1), dt.time(0), TZ))
        cols = ", ".join(f"max(value) FILTER (signal = '{s}')::FLOAT AS {s}" for s in dv.SIGNALS)
        w = self.q(f"""SELECT date_trunc('second', ts_utc) AS ts_utc, {cols} FROM raw
                       WHERE plan = 'fast' AND meter_id = ? AND ts_utc >= ? AND ts_utc < ?
                       GROUP BY 1 ORDER BY 1""", [meter, a, b])
        w.index = pd.DatetimeIndex(self.to_local(w["ts_utc"]).dt.tz_localize(None))
        return w.drop(columns="ts_utc")

    def nilm_update(self):
        """Analyse all complete days that have no result yet (in the background, one job at a time)."""
        import daily
        return self.heavy("nilm_daily", lambda: daily.update(self.seconds_of_day, self.recorded_days(), METERS), ttl=1800, retry_after=600)

    def night_table(self) -> pd.DataFrame:
        """Mean power 01:00-05:00 per day and meter (W), nights with at least 3.5 h of data."""
        def f():
            df = self.q("""SELECT meter_id, ts_utc, avg FROM agg WHERE rate = '1min' AND signal = 'p_total_w'""")
            t = self.to_local(df["ts_utc"])
            df = df.assign(day=t.dt.date)[t.dt.hour.between(1, 4)]
            g = df.groupby(["day", "meter_id"])["avg"].agg(["mean", "size"]).reset_index()
            return g[g["size"] >= 210].pivot(index="day", columns="meter_id", values="mean").sort_index()
        return self.cached("night_table", f, ttl=1800)

    def energy_kpis(self) -> tuple[pd.DataFrame, pd.DataFrame, dt.date] | None:
        """KPIs of the last 7 complete days and of the 7 days before, per meter and for all meters together."""
        def f():
            import daily
            last = self.db_last_time()
            if last is None:
                return None
            end = last.date()
            df = self.q("""SELECT meter_id, ts_utc, signal, avg FROM agg WHERE rate = '1min' AND ts_utc >= ?
                           AND signal IN ('p_total_w', 'p_l1_w', 'p_l2_w', 'p_l3_w')""",
                        [self.utc_naive(dt.datetime.combine(end - dt.timedelta(days=14), dt.time(0), TZ))])
            if df.empty:
                return None
            w = df.pivot_table(index=["meter_id", "ts_utc"], columns="signal", values="avg").reset_index()
            w["t"] = self.to_local(w["ts_utc"]).dt.tz_localize(None)
            w = w.drop(columns="ts_utc")
            n = w.groupby("t")["meter_id"].transform("nunique")
            tot = w[n == len(METERS)].drop(columns="meter_id").groupby("t").sum().reset_index().assign(meter_id="all")
            w = pd.concat([w, tot], ignore_index=True)
            return daily.energy_kpis(w, end), daily.energy_kpis(w, end - dt.timedelta(days=7)), end
        return self.cached("energy_kpis", f, ttl=1800)

    def live_1min(self, signals, meters, after: dict) -> pd.DataFrame:
        """1-min avg/min/max from the live file, only for minutes after DuckDB's last minute of each meter."""
        lv = self.live.fresh()
        if lv.empty:
            return pd.DataFrame(columns=["meter_id", "ts_utc", "signal", "avg", "min", "max"])
        d = lv[lv.signal.isin(list(signals)) & lv.meter_id.isin(list(meters))].copy()
        d["ts_utc"] = d["ts_utc"].dt.floor("min")
        g = d.groupby(["meter_id", "ts_utc", "signal"])["value"].agg(["mean", "min", "max"]).reset_index()
        g = g.rename(columns={"mean": "avg"})
        cut = g["meter_id"].map(after).fillna(pd.Timestamp("1970-01-01"))
        return g[g["ts_utc"] > cut]

    def total_power_day(self, day: dt.date) -> pd.Series:
        """Sum of p_total_w of all meters, 1-min means, for one local day (index: local time)."""
        return self.campus_power_day(day, "p_total_w")

    def campus_power_day(self, day: dt.date, signal: str = "p_total_w") -> pd.Series:
        """Sum of one power signal (p_total_w or p_l1_w/p_l2_w/p_l3_w) over the five meters, kW, 1-min means."""
        start = dt.datetime.combine(day, dt.time(0), TZ)
        df = self.series_1min([signal], METERS, start, start + dt.timedelta(days=1))
        if df.empty:
            return pd.Series(dtype=float)
        wide = df.pivot_table(index="t", columns="meter_id", values="avg")
        wide = wide[wide.notna().sum(axis=1) >= 4]           # only minutes with >= 4 of 5 meters
        return wide.sum(axis=1, min_count=4) / 1000.0

    # ---- KPIs ---------------------------------------------------------------------------------
    def energy_day_kwh(self, day: dt.date) -> pd.Series:
        """kWh per meter for one local day from the 1-min power means (sum of kW * 1/60 h)."""
        start = dt.datetime.combine(day, dt.time(0), TZ)
        df = self.series_1min(["p_total_w"], METERS, start, start + dt.timedelta(days=1))
        return df.groupby("meter_id")["avg"].sum() / 1000.0 / 60.0

    # ---- smart alerts and forecast (computed in the background, see alerts.py / forecast.py) ----
    def _log_alarm_changes(self, status: dict) -> None:
        """Write one line to state/alarms.csv whenever a meter's level changes (the alarm report)."""
        import eventlog
        if not hasattr(self, "_levels"):
            self._levels = eventlog.last_levels()
        for m, info in status.items():
            old, new = self._levels.get(m), info["level"]
            if old == new or (old is None and new in ("normal", "learning")):
                self._levels[m] = new
                continue
            d = info["devs"]
            eventlog.append("alarms", meter=m, **{"from": old or "", "to": new},
                            hard=";".join(info["hard"]), causes=";".join(info["causes"]),
                            signals=";".join(sorted(set(d["signal"]))) if len(d) else "")
            self._levels[m] = new

    def alert_state(self, wait: float = 0.0):
        """Breathing bands, deviations and one status per meter. Recomputed every 4 min in the background."""
        return self.heavy("alerts", self._compute_alerts, ttl=240, retry_after=120, wait=wait)

    def _compute_alerts(self) -> dict:
        import alerts as al
        now = dt.datetime.now(TZ)
        last = self.last_time()
        day = last.date()
        midnight = dt.datetime.combine(day, dt.time(0), TZ)
        hist = self.series_10min(list(al.BAND_SIGNALS) + ["p_total_w"], METERS, midnight - dt.timedelta(days=42), midnight)
        # from 1 h before midnight: no blind spot after 00:00, and "since" shows when a deviation really began
        today = self.series_1min(list(al.BAND_SIGNALS), METERS, midnight - dt.timedelta(hours=1), last + dt.timedelta(minutes=1))
        hb = hist[hist["signal"].isin(list(al.BAND_SIGNALS))]
        band = al.bands(hb, day)
        prev = al.bands(hb[pd.to_datetime(hb["t"]) < pd.Timestamp(midnight - dt.timedelta(days=1))], day - dt.timedelta(days=1))
        if len(prev):
            prev = prev[prev["slot"] >= (24 * 60 - 60) // al.SLOT_MIN].assign(slot=lambda x: x["slot"] - 24 * 60 // al.SLOT_MIN)
        devs = al.drop_low_current_thd(al.deviations(today, pd.concat([prev, band], ignore_index=True), day=day), today)
        ready = set(band.loc[band["n_days"] >= al.MIN_DAYS, "meter_id"]) if len(band) else set()
        hard: dict[str, list[str]] = {}
        seen, lm = self.last_seen(), self.latest_minute()
        for m in METERS:
            if m not in seen.index or (last - seen.loc[m, "t"]).total_seconds() >= 900:
                hard.setdefault(m, []).append("hard_nodata")
            elif m in lm.index:
                for p in ("l1", "l2", "l3"):
                    v = lm.loc[m].get(f"u_{p}n_v") if f"u_{p}n_v" in lm.columns else None
                    if v is not None and pd.notna(v) and (v < 207 or v > 253):
                        hard.setdefault(m, []).append(f"hard_voltage:{p.upper()}:{v:.0f}")
        status = al.meter_status(METERS, devs, hard, {m for m in METERS if m not in ready}, now)
        camp = hist[hist["signal"].isin(al.CAMPUS_SIGNALS)]
        cband = pd.DataFrame()
        if len(camp):
            w = camp.pivot_table(index=["t", "signal"], columns="meter_id", values="avg")
            w = w[w.notna().sum(axis=1) >= 4].sum(axis=1).rename("avg").reset_index()
            w["meter_id"] = "campus"
            cband = al.bands(w, day, units={s_: "W" for s_ in al.CAMPUS_SIGNALS})
        self._log_alarm_changes(status)
        return {"status": status, "devs": devs, "campus_band": cband, "day": day, "computed": now}

    def hourly_kwh(self) -> pd.DataFrame:
        """Energy per local hour, all five meters summed (hours with >= 4 meters), last 6 weeks: date, hour, kwh."""
        def f():
            start = self.utc_naive(dt.datetime.now(TZ) - dt.timedelta(days=42))
            df = self.q("""SELECT meter_id, date_trunc('hour', ts_utc) AS h, sum(avg) / 60000.0 AS kwh, count(*) AS n FROM agg
                           WHERE rate = '1min' AND signal = 'p_total_w' AND ts_utc >= ? GROUP BY 1, 2""", [start])
            if df.empty:
                return pd.DataFrame(columns=["date", "hour", "kwh"])
            df = df[df["n"] >= 50]                               # an hour counts if >= 50 of its 60 minutes exist
            df["t"] = self.to_local(df["h"])
            g = df.groupby("t").agg(kwh=("kwh", "sum"), meters=("meter_id", "nunique")).reset_index()
            g = g[g["meters"] >= 4]
            return pd.DataFrame({"date": g["t"].dt.date, "hour": g["t"].dt.hour, "kwh": g["kwh"]})
        return self.cached("hourly_kwh", f, ttl=900)

    def energy_per_day(self) -> pd.DataFrame:
        def f():
            df = self.q("""SELECT meter_id, ts_utc, avg FROM agg WHERE rate = '1min' AND signal = 'p_total_w'""")
            df["day"] = self.to_local(df["ts_utc"]).dt.date
            out = df.groupby(["day", "meter_id"]).agg(kwh=("avg", lambda s: s.sum() / 60000.0), minutes=("avg", "size"))
            return out.reset_index()
        return self.cached("energy_days", f, 300)

    def base_load(self, night_of: dt.date) -> pd.Series:
        """Mean power 01:00-05:00 local of the night before `night_of`, per meter, kW."""
        start = dt.datetime.combine(night_of, dt.time(1), TZ)
        df = self.series_1min(["p_total_w"], METERS, start, start + dt.timedelta(hours=4))
        return df.groupby("meter_id")["avg"].mean() / 1000.0

    def completeness_day(self, day: dt.date) -> pd.Series:
        """Share of 1-s readings per meter from the first reading of the day (or 00:00) to the last."""
        start = dt.datetime.combine(day, dt.time(0), TZ)
        df = self.q("""SELECT meter_id, count(*) AS n, min(ts_utc) AS t0, max(ts_utc) AS t1 FROM readings
                       WHERE plan = 'fast' AND ts_utc >= ? AND ts_utc < ? GROUP BY 1""",
                    [self.utc_naive(start), self.utc_naive(start + dt.timedelta(days=1))])
        if df.empty:
            return pd.Series(dtype=float)
        t0 = df["t0"].min()
        span = (df["t1"].max() - t0).total_seconds() + 1
        return (df.set_index("meter_id")["n"] / span).clip(upper=1.0)

    # ---- harmonics ----------------------------------------------------------------------------
    def harmonics_latest(self, meter: str) -> pd.DataFrame:
        df = self.q("""SELECT signal, avg, ts_utc FROM agg WHERE rate = '10min' AND meter_id = ?
                       AND (signal LIKE 'u\\_l_n\\_h__\\_v' ESCAPE '\\' OR signal LIKE 'i\\_l_\\_h__\\_a' ESCAPE '\\'
                            OR signal LIKE 'i\\_n\\_h__\\_a' ESCAPE '\\')
                       AND ts_utc = (SELECT max(ts_utc) FROM agg WHERE rate = '10min' AND meter_id = ?
                                     AND signal = 'u_l1n_h01_v')""", [meter, meter])
        if df.empty:
            return df
        p = df["signal"].str.extract(r"^(?P<kind>[ui])_(?P<phase>l\d|n)n?_h(?P<order>\d\d)_[va]$")
        df = pd.concat([df, p], axis=1).dropna(subset=["order"])
        df["order"] = df["order"].astype(int)
        df["t"] = self.to_local(df["ts_utc"])
        return df

    # ---- analysis package (health report, EN 50160) -----------------------------------------
    def _import(self, sub: str, module: str):
        if not self.analysis_dir:
            return None
        # Load the file from THIS analysis folder by its path, under a private name.
        # A plain import could return a module of the same name that something else
        # (e.g. the analysis package's own tests) already loaded from another folder.
        path = Path(self.analysis_dir) / sub / f"{module}.py"
        key = f"_its_analysis_{sub}_{module}"
        mod = sys.modules.get(key)
        if mod is not None and getattr(mod, "__file__", None) == str(path):
            return mod
        folder = str(path.parent)
        if folder not in sys.path:  # for imports between the package's own files
            sys.path.insert(0, folder)
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(key, path)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[key] = mod
            spec.loader.exec_module(mod)
            return mod
        except Exception:
            sys.modules.pop(key, None)
            return None

    def health(self, days=7, wait=3.0):
        hr = self._import("ingest", "health_report")
        if hr is None:
            return None
        def f():
            c = self.con()
            try:
                return hr.health_tables(c, days)
            finally:
                c.close()
        return self.heavy(("health", days), f, ttl=600, wait=wait)

    def en50160(self, wait=3.0):
        """EN 50160 tables, or None (no analysis package) or PENDING (still being computed after `wait` s)."""
        en = self._import("en50160", "en50160_weekly")
        if en is None:
            return None
        def f():
            c = self.con()
            try:
                weekly = en.weekly_table(c)
                return {"weekly": weekly, "summary": en.meter_summary(weekly), "events": en.event_list(c)}
            finally:
                c.close()
        return self.heavy("en50160", f, ttl=1800, wait=wait)

    def status_events(self, limit=40) -> pd.DataFrame:
        df = self.q("""SELECT ts_utc, meter_id, event, detail FROM status
                       WHERE event NOT IN ('values_refused') ORDER BY ts_utc DESC LIMIT ?""", [limit])
        df["t"] = self.to_local(df["ts_utc"])
        return df
