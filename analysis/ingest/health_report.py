"""
health_report.py - data health report for the DuckDB file written by ingest.py.

ITS Case Study 1, version 0.2 (28 Nov 2026). Works on the tables written by ingest.py 0.2.

Answers four questions, per meter, UTC day (= day file) and plan:
  1. Completeness: how many of the expected samples are there?
       complete_day     = samples / samples in a full day      (fast 86 400, slow 8 640, harmonics 1 440)
       complete_running = samples / samples while the collector was running that day
                          (first to last sample of ANY meter in that file; this is the fair number for
                           the first day, today's partial file and days with a collector stop)
  2. Gaps: holes in each meter's own series longer than a threshold (default fast 5 s, slow 30 s,
     harmonics 180 s), plus a count of small gaps (e.g. the 3 s gap per minute of v1.0.2).
  3. Outages: 'offline' status events, paired with the next 'online' of the same meter and connection.
  4. Other status events per day (start, values_refused, upload_failed, raw_paused, ...).

Output: one HTML file (opens in any browser) plus CSV files, in --out.
Local times in the report are Europe/Berlin.

Usage
  py health_report.py --db its.duckdb --out health            (last 7 days)
  py health_report.py --db its.duckdb --out health --days 30
  import health_report as hr; tables = hr.health_tables(con, days=7)   (for the dashboard Admin page)
"""
from __future__ import annotations

import argparse
import html
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import pandas as pd

TZ = ZoneInfo("Europe/Berlin")
METERS = ["R2115", "R2239", "R3105", "R3214", "R3236"]   # the five released meters
PERIOD_S = {"fast": 1, "slow": 10, "harmonics": 60}     # plans in collector v1.0.2/1.0.3
GAP_MIN_S = {"fast": 5, "slow": 30, "harmonics": 180}    # missing time that counts as a listed gap
GOOD, WARN = 0.99, 0.95                                    # colour thresholds in the HTML grid


def _since(con, days):
    hi = con.execute("SELECT max(file_day) FROM ingest_log").fetchone()[0]
    if hi is None:
        raise SystemExit("ingest_log is empty: run ingest.py first")
    return hi - timedelta(days=days - 1)


def completeness(con, since) -> pd.DataFrame:
    plans = ", ".join(f"('{p}', {s})" for p, s in PERIOD_S.items())
    meters = ", ".join(f"('{m}')" for m in METERS)
    return con.execute(f"""
    WITH p(plan, period_s) AS (VALUES {plans}),
    m(meter_id) AS (SELECT * FROM (VALUES {meters}) UNION SELECT DISTINCT meter_id FROM readings
                    WHERE meter_id IS NOT NULL AND meter_id NOT IN ('all', 'sciebo')),
    d AS (SELECT file_day, plans_loaded FROM ingest_log WHERE file_day >= ?),
    -- the collector's running window per day file: first to last sample of any meter
    win AS (SELECT file_day, plan, min(ts_utc) AS t0, max(ts_utc) AS t1
            FROM readings WHERE file_day >= ? GROUP BY ALL),
    obs AS (SELECT file_day, meter_id, plan,
                   count(DISTINCT time_bucket(to_seconds(period_s), ts_utc)) AS samples,
                   round(avg(latency_ms)) AS avg_read_ms, round(max(latency_ms)) AS max_read_ms
            FROM readings JOIN p USING (plan) WHERE file_day >= ? GROUP BY ALL)
    SELECT d.file_day, m.meter_id, p.plan,
           coalesce(obs.samples, 0) AS samples,
           obs.avg_read_ms, obs.max_read_ms,
           86400 // p.period_s AS expected_day,
           CASE WHEN win.t0 IS NULL THEN 0
                ELSE CAST(floor((epoch(win.t1) - epoch(win.t0)) / p.period_s) AS BIGINT) + 1 END AS expected_running,
           win.t0 AS running_from_utc, win.t1 AS running_to_utc,
           coalesce(obs.samples, 0) / (86400 // p.period_s) AS complete_day,
           coalesce(obs.samples, 0) / NULLIF(expected_running, 0) AS complete_running
    FROM d CROSS JOIN m CROSS JOIN p
    LEFT JOIN win ON win.file_day = d.file_day AND win.plan = p.plan
    LEFT JOIN obs ON obs.file_day = d.file_day AND obs.meter_id = m.meter_id AND obs.plan = p.plan
    WHERE d.plans_loaded = 'all' OR list_contains(string_split(d.plans_loaded, ','), p.plan)
    ORDER BY d.file_day, m.meter_id, p.plan
    """, [since, since, since]).df()


def gaps(con, since):
    """Returns (gap list, small-gap summary per day/meter/plan)."""
    plans = ", ".join(f"('{p}', {s}, {GAP_MIN_S[p]})" for p, s in PERIOD_S.items())
    base = f"""
    WITH p(plan, period_s, min_gap_s) AS (VALUES {plans}),
    t AS (SELECT DISTINCT meter_id, plan, time_bucket(to_seconds(period_s), ts_utc) AS ts
          FROM readings JOIN p USING (plan) WHERE file_day >= ?),
    l AS (SELECT meter_id, plan, lag(ts) OVER (PARTITION BY meter_id, plan ORDER BY ts) AS prev, ts
          FROM t),
    g AS (SELECT l.meter_id, l.plan, prev AS last_before_utc, ts AS first_after_utc,
                 epoch(ts) - epoch(prev) - period_s AS missing_s, min_gap_s, period_s
          FROM l JOIN p USING (plan) WHERE epoch(ts) - epoch(prev) > period_s)
    """
    big = con.execute(base + """
        SELECT meter_id, plan, last_before_utc, first_after_utc, missing_s,
               missing_s // period_s AS missing_samples
        FROM g WHERE missing_s >= min_gap_s ORDER BY last_before_utc, meter_id, plan""",
                      [since]).df()
    small = con.execute(base + """
        SELECT CAST(first_after_utc AS DATE) AS day_utc, meter_id, plan,
               count(*) AS small_gaps, sum(missing_s) AS small_gap_missing_s
        FROM g WHERE missing_s < min_gap_s GROUP BY ALL ORDER BY ALL""", [since]).df()
    return big, small


def outages(con, since) -> pd.DataFrame:
    """Outages from the status history. collector.py writes 'offline' (no connection name) when a
    meter stops answering, and 'online ..., back after N s' when it answers again (with
    '(harmonics connection)' for the second connection). Each 'back after' line is one finished
    outage; 'offline' lines without a later recovery (before the next collector start) are open."""
    st = con.execute("""
        SELECT meter_id, ts_utc, event, detail FROM status
        WHERE file_day >= ? - 1 AND (event IN ('online', 'offline') OR (meter_id = 'all' AND event = 'start'))
        ORDER BY ts_utc""", [since]).df()
    cols = ["meter_id", "connection", "offline_utc", "back_online_utc", "duration_s", "detail"]
    if st.empty:
        return pd.DataFrame(columns=cols)
    st["run"] = ((st.meter_id == "all") & (st.event == "start")).cumsum()
    out = []
    for (meter, run), g in st[st.meter_id != "all"].groupby(["meter_id", "run"], sort=False):
        offs = list(g[g.event == "offline"].itertuples())
        backs = [r for r in g[g.event == "online"].itertuples() if "back after" in str(r.detail)]
        for b in backs:
            s_back = float(re.search(r"back after (\d+(?:\.\d+)?) s", b.detail).group(1))
            t_off = b.ts_utc - pd.Timedelta(seconds=s_back)
            conn = "harmonics" if "harmonics connection" in b.detail else "main"
            # the offline line that belongs to it: the latest one at or before t_off + 5 s
            cand = [o for o in offs if o.ts_utc <= t_off + pd.Timedelta(seconds=5)]
            o = cand[-1] if cand else None
            if o is not None:
                offs.remove(o)
            out.append((meter, conn, t_off, b.ts_utc, s_back, o.detail if o is not None else ""))
        for o in offs:   # no recovery seen (yet), or the collector was restarted meanwhile
            out.append((meter, "?", o.ts_utc, pd.NaT, None, o.detail))
    df = pd.DataFrame(out, columns=cols)
    df = df[df.offline_utc >= pd.Timestamp(since)]
    return df.sort_values("offline_utc").reset_index(drop=True)


def event_counts(con, since) -> pd.DataFrame:
    return con.execute("""
        SELECT file_day, event, count(*) AS n, count(DISTINCT meter_id) AS meters
        FROM status WHERE file_day >= ? GROUP BY ALL ORDER BY ALL""", [since]).df()


def files(con, since) -> pd.DataFrame:
    return con.execute("""
        SELECT file_day, file_name, round(size_bytes / 1e6, 1) AS size_mb, collector_versions,
               old_harmonic_names, plans_loaded, readings, rows_raw, rows_agg, rows_status, ts_min, ts_max,
               ingested_at
        FROM ingest_log WHERE file_day >= ? ORDER BY file_day""", [since]).df()


def health_tables(con, days=7) -> dict[str, pd.DataFrame]:
    since = _since(con, days)
    big, small = gaps(con, since)
    return {"files": files(con, since), "completeness": completeness(con, since),
            "gaps": big, "small_gaps": small, "outages": outages(con, since),
            "events": event_counts(con, since)}


# ---------------------------------------------------------------------------------------------
def _local(ts):
    if ts is None or pd.isna(ts):
        return ""
    return pd.Timestamp(ts).tz_localize("UTC").tz_convert(TZ).strftime("%a %d.%m. %H:%M:%S")


def _dur(s):
    if s is None or pd.isna(s):
        return "still offline / no 'online' yet"
    s = int(s)
    return f"{s // 3600} h {s % 3600 // 60:02d} min" if s >= 3600 else f"{s // 60} min {s % 60:02d} s"


def _table(df, cols=None):
    if df is None or df.empty:
        return "<p class=none>None.</p>"
    df = df[cols] if cols else df
    head = "".join(f"<th>{html.escape(str(c))}</th>" for c in df.columns)
    def cell(v):
        if v is None or (not isinstance(v, (list, tuple)) and pd.isna(v)):
            return ""
        if isinstance(v, pd.Timestamp) and v == v.normalize():
            return f"{v:%Y-%m-%d}"
        return str(v)
    rows = "".join("<tr>" + "".join(f"<td>{html.escape(cell(v))}</td>" for v in r) + "</tr>"
                   for r in df.itertuples(index=False))
    return f"<table><tr>{head}</tr>{rows}</table>"


def _grid(c: pd.DataFrame, plan: str) -> str:
    x = c[c.plan == plan]
    if x.empty:
        return "<p class=none>Plan not loaded.</p>"
    days = sorted(x.file_day.unique())
    meters = sorted(x.meter_id.unique())
    out = ["<table class=grid><tr><th>meter</th>"
           + "".join(f"<th>{pd.Timestamp(d):%a %d.%m.}</th>" for d in days) + "</tr>"]
    for m in meters:
        out.append(f"<tr><th>{m}</th>")
        for d in days:
            r = x[(x.meter_id == m) & (x.file_day == d)].iloc[0]
            v = r.complete_running
            cls = "na" if pd.isna(v) else "good" if v >= GOOD else "warn" if v >= WARN else "bad"
            txt = "–" if pd.isna(v) else f"{100 * v:.1f} %"
            tip = (f"{int(r.samples):,} of {int(r.expected_running):,} while running; "
                   f"{100 * r.complete_day:.1f} % of a full day")
            out.append(f"<td class={cls} title='{tip}'>{txt}<small>{100 * r.complete_day:.0f} % day</small></td>")
        out.append("</tr>")
    return "".join(out) + "</table>"


def write_report(con, out_dir: str, days=7) -> Path:
    t = health_tables(con, days)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for k, df in t.items():
        df.to_csv(out / f"{k}.csv", index=False)
    c = t["completeness"]
    g = t["gaps"].copy()
    o = t["outages"].copy()
    if not g.empty:
        g["from (Berlin)"] = g.last_before_utc.map(_local)
        g["to (Berlin)"] = g.first_after_utc.map(_local)
        g["missing"] = g.missing_s.map(_dur)
    if not o.empty:
        o["offline (Berlin)"] = o.offline_utc.map(_local)
        o["back online (Berlin)"] = o.back_online_utc.map(_local)
        o["duration"] = o.duration_s.map(_dur)
    f = t["files"]
    first, last = f.file_day.min(), f.file_day.max()
    has = c.groupby("meter_id").samples.transform("sum") > 0
    no_data = sorted(c.loc[~has, "meter_id"].unique())
    cw = c[has & c.complete_running.notna()]
    worst = cw.loc[cw.complete_running.idxmin()] if len(cw) else None
    total_off = o.duration_s.fillna(0).sum() if not o.empty else 0

    summary = [f"{len(f)} day file(s), {pd.Timestamp(first):%d.%m.} to {pd.Timestamp(last):%d.%m.%Y}.",
               f"{len(o)} offline event(s)" + (f", {_dur(total_off)} in total." if len(o) else "."),
               f"{len(g)} gap(s) above the thresholds "
               f"({', '.join(f'{p} {s} s' for p, s in GAP_MIN_S.items())})."]
    if no_data:
        summary.append("No data at all from " + ", ".join(no_data) + " in these days.")
    if worst is not None:
        summary.append(f"Lowest completeness while running: {worst.meter_id} {worst.plan} on "
                       f"{pd.Timestamp(worst.file_day):%d.%m.} with {100 * worst.complete_running:.1f} %.")
    vers = sorted({v for x in f.collector_versions.dropna() for v in x.split(",")})
    if f.old_harmonic_names.any():
        summary.append("Old v1.0.2 harmonic names were found and renamed on "
                       + ", ".join(f"{pd.Timestamp(d):%d.%m.}" for d in f.file_day[f.old_harmonic_names]))
    if len(vers):
        summary.append("Collector version(s): " + ", ".join(vers) + ".")

    now = datetime.now(timezone.utc).astimezone(TZ).strftime("%d.%m.%Y %H:%M")
    doc = f"""<!doctype html><html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1">
<title>Data health report</title>
<style>
:root {{ --bg:#fff; --fg:#1d232a; --mute:#5f6b76; --line:#dde2e7; --good:#d7f0dc; --warn:#fbeec6; --bad:#f7d3cf; --na:#eef0f2; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#15191d; --fg:#e6e9ec; --mute:#9aa5af; --line:#2c333a; --good:#1f4029; --warn:#4a3f17; --bad:#4d2320; --na:#22282e; }} }}
body {{ background:var(--bg); color:var(--fg); font:14px/1.45 system-ui, sans-serif; margin:0 auto; max-width:1100px; padding:24px 16px; }}
h1 {{ font-size:22px; margin:0 0 4px; }} h2 {{ font-size:17px; margin:28px 0 8px; }}
.mute, .none {{ color:var(--mute); }}
table {{ border-collapse:collapse; margin:6px 0 12px; display:block; overflow-x:auto; }}
th, td {{ border:1px solid var(--line); padding:4px 8px; text-align:left; white-space:nowrap; }}
.grid td {{ text-align:center; min-width:72px; }} .grid small {{ display:block; color:var(--mute); font-size:11px; }}
.good {{ background:var(--good); }} .warn {{ background:var(--warn); }} .bad {{ background:var(--bad); }} .na {{ background:var(--na); }}
ul {{ padding-left:20px; }}
</style></head><body>
<h1>Data health report</h1>
<p class=mute>ITS Case Study 1, five Janitza meters. Made {now} (Berlin) from the DuckDB file. Days are UTC days (one day file each, starting 01:00 Berlin in winter).</p>
<ul>{''.join(f'<li>{html.escape(s)}</li>' for s in summary)}</ul>

<h2>Completeness of the 1 s values (fast)</h2>
<p class=mute>Big number: share of seconds present while the collector was running that day. Small number: share of a full day. Green ≥ {GOOD:.0%}, yellow ≥ {WARN:.0%}, red below.</p>
{_grid(c, 'fast')}
<h2>Completeness of the 10 s values (slow)</h2>
{_grid(c, 'slow')}
<h2>Completeness of the harmonics (60 s)</h2>
{_grid(c, 'harmonics')}

<h2>Outages (offline events)</h2>
{_table(o, ['meter_id', 'connection', 'offline (Berlin)', 'back online (Berlin)', 'duration', 'detail'] if not o.empty else None)}

<h2>Gaps in the data</h2>
<p class=mute>Holes in each meter's own series, at least {GAP_MIN_S['fast']} s (fast), {GAP_MIN_S['slow']} s (slow), {GAP_MIN_S['harmonics']} s (harmonics). Shorter gaps are counted below.</p>
{_table(g, ['meter_id', 'plan', 'from (Berlin)', 'to (Berlin)', 'missing', 'missing_samples'] if not g.empty else None)}
<h2>Small gaps per day</h2>
{_table(t['small_gaps'])}

<h2>Status events per day</h2>
{_table(t['events'])}
<h2>Day files loaded</h2>
{_table(f)}
<p class=mute>CSV versions of every table are next to this file.</p>
</body></html>"""
    path = out / f"health_report_{pd.Timestamp(last):%Y-%m-%d}.html"
    path.write_text(doc, encoding="utf-8")
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="Data health report from the ingest.py DuckDB file.")
    ap.add_argument("--db", default="its.duckdb")
    ap.add_argument("--out", default="health")
    ap.add_argument("--days", type=int, default=7, help="last N day files (default 7)")
    a = ap.parse_args(argv)
    con = duckdb.connect(a.db, read_only=True)
    p = write_report(con, a.out, a.days)
    print(f"report: {p}")


if __name__ == "__main__":
    main()
