"""Read-only data access for the dashboard (DuckDB file written by analysis/ingest/ingest.py).

Every function opens a short read-only connection, so the dashboard never blocks update.sh /
update.bat. Times in the database are naive UTC; everything returned here is Europe/Berlin.
"""
from __future__ import annotations

import datetime as dt
import sys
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


class DataSource:
    def __init__(self, db_path: str, analysis_dir: str | None = None):
        self.db_path = str(Path(db_path).expanduser())
        self.analysis_dir = Path(analysis_dir).expanduser() if analysis_dir else None
        self._cache: dict = {}

    # ---- basics -----------------------------------------------------------------------------
    def con(self):
        for attempt in range(3):                      # the updater may hold the write lock for a moment
            try:
                return duckdb.connect(self.db_path, read_only=True)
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

    def cached(self, key, fn, ttl=60):
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        try:
            val = fn()
        except duckdb.IOException:
            if hit:                                   # database busy (update running): show the last result
                return hit[1]
            raise
        self._cache[key] = (time.time(), val)
        return val

    def clear(self):
        """Called by live.py after new data was loaded."""
        self._cache.clear()

    @staticmethod
    def to_local(s: pd.Series) -> pd.Series:
        return pd.to_datetime(s).dt.tz_localize("UTC").dt.tz_convert(TZ)

    @staticmethod
    def utc_naive(t: dt.datetime) -> dt.datetime:
        return t.astimezone(UTC).replace(tzinfo=None)

    # ---- state ------------------------------------------------------------------------------
    def last_time(self) -> dt.datetime | None:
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
        df["t"] = self.to_local(df["t"])
        return df.set_index("meter_id")

    # ---- latest values ----------------------------------------------------------------------
    def latest_minute(self) -> pd.DataFrame:
        """Last complete 1-min average of every signal, per meter (wide: meter x signal)."""
        def f():
            df = self.q("""SELECT meter_id, signal, avg FROM agg WHERE rate = '1min'
                           AND ts_utc >= (SELECT max(ts_utc) FROM agg WHERE rate = '1min') - INTERVAL 3 MINUTE
                           QUALIFY row_number() OVER (PARTITION BY meter_id, signal ORDER BY ts_utc DESC) = 1""")
            return df.pivot(index="meter_id", columns="signal", values="avg")
        return self.cached("latest_min", f, 30)

    # ---- time series ------------------------------------------------------------------------
    def series_1min(self, signals, meters, start: dt.datetime, end: dt.datetime) -> pd.DataFrame:
        df = self.q("""SELECT meter_id, ts_utc, signal, avg, min, max FROM agg
                       WHERE rate = '1min' AND signal IN (SELECT unnest(?)) AND meter_id IN (SELECT unnest(?))
                       AND ts_utc >= ? AND ts_utc < ? ORDER BY ts_utc""",
                    [list(signals), list(meters), self.utc_naive(start), self.utc_naive(end)])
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
        df["t"] = self.to_local(df["ts_utc"])
        return df

    def total_power_day(self, day: dt.date) -> pd.Series:
        """Sum of p_total_w of all meters, 1-min means, for one local day (index: local time)."""
        start = dt.datetime.combine(day, dt.time(0), TZ)
        df = self.series_1min(["p_total_w"], METERS, start, start + dt.timedelta(days=1))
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
        path = str(self.analysis_dir / sub)
        if path not in sys.path:
            sys.path.insert(0, path)
        try:
            return __import__(module)
        except Exception:
            return None

    def health(self, days=7):
        hr = self._import("ingest", "health_report")
        if hr is None:
            return None
        def f():
            c = self.con()
            try:
                return hr.health_tables(c, days)
            finally:
                c.close()
        return self.cached(("health", days), f, 300)

    def en50160(self):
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
        return self.cached("en50160", f, 600)

    def status_events(self, limit=40) -> pd.DataFrame:
        df = self.q("""SELECT ts_utc, meter_id, event, detail FROM status
                       WHERE event NOT IN ('values_refused') ORDER BY ts_utc DESC LIMIT ?""", [limit])
        df["t"] = self.to_local(df["ts_utc"])
        return df
