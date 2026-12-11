"""
EN 50160 weekly evaluation for the ITS Case Study 1 power quality page.

Version 0.2 (28 Nov 2026). See EN50160_evaluation_rules_v0.2.md for the rules and the reasons.
Decided by Kareem 28 Nov: EN 50160:2010 + A1 limits; flagged intervals are NOT excluded
(exclude_flagged=False); week = Monday-Monday Europe/Berlin, verdict only with >= 90 % coverage.
Also decided: values valid with >= 80 % of samples; a meter passes only if all 3 phases pass.

INPUT CONTRACT (ASSUMPTION, to be aligned with Mayank's ingest.py):
  pq_10min(meter_id VARCHAR, ts_utc TIMESTAMP, signal VARCHAR, avg DOUBLE, min DOUBLE, max DOUBLE, n BIGINT)
      collector 10 min aggregates; ts_utc = START of the 10 min interval, naive UTC
  pq_1s(meter_id VARCHAR, ts_utc TIMESTAMP, signal VARCHAR, value DOUBLE)
      raw 1 s values (needed only for f_hz and for the event list)
If ingest.py stores the data wide (one column per signal), create these two as VIEWs with UNPIVOT.

OUTPUT: one row per (week, meter, parameter, phase) with the share of valid intervals inside the
limit and a verdict PASS / FAIL / NO_DATA.

Usage:
    import duckdb, en50160_weekly as en
    con = duckdb.connect("its.duckdb")
    df = en.weekly_table(con)            # pandas DataFrame
    summary = en.meter_summary(df)       # all phases must pass
    ev = en.event_list(con)              # dips / swells / interruptions >= 1 s (indicative)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

UN = 230.0            # nominal voltage L-N, V (LV 4-wire, EN 50160)
TZ = "Europe/Berlin"  # week = Monday 00:00 to Monday 00:00 local time (DECIDED)

# Sample thresholds per interval (DECIDED 28 Nov: >= 80 % of samples; EN 50160 gives no numbers)
MIN_N_10MIN_FROM_1S = 480   # >= 80 % of the 600 one-second samples in a 10 min interval
MIN_N_10MIN_FROM_10S = 48   # >= 80 % of the 60 ten-second samples (unbalance)
MIN_N_10MIN_FROM_60S = 8    # >= 8 of the 10 harmonic snapshots
MIN_N_10S_FROM_1S = 8       # >= 8 of 10 one-second samples for a 10 s frequency value
MIN_WEEK_COVERAGE = 0.90    # DECIDED: week counts only if >= 90 % of its intervals are valid

# EN 50160:2010 + A1 Table 1: individual harmonic voltages in % of the fundamental, orders 2..25
HARMONIC_LIMITS_PCT = {
    2: 2.0, 3: 5.0, 4: 1.0, 5: 6.0, 6: 0.5, 7: 5.0, 8: 0.5, 9: 1.5, 10: 0.5, 11: 3.5,
    12: 0.5, 13: 3.0, 14: 0.5, 15: 0.5, 16: 0.5, 17: 2.0, 18: 0.5, 19: 1.5, 20: 0.5,
    21: 0.5, 22: 0.5, 23: 1.5, 24: 0.5, 25: 1.5,
}

# (param, lo, hi, required share inside [lo, hi], interval in s)
LIMITS = [
    ("voltage_95",      0.90 * UN, 1.10 * UN, 0.95,  600),   # 207.0 .. 253.0 V
    ("voltage_100",     0.85 * UN, 1.10 * UN, 1.00,  600),   # 195.5 .. 253.0 V
    ("frequency_995",   49.5,      50.5,      0.995, 10),    # EN 50160: 99.5 % of a YEAR
    ("frequency_100",   47.0,      52.0,      1.00,  10),
    ("unbalance",       None,      2.0,       0.95,  600),
    ("thd_u_meter",     None,      8.0,       0.95,  600),   # meter's own THD (order range unknown)
    ("thd_u_h2_40",     None,      8.0,       0.95,  600),   # THD computed from orders 2..40
] + [(f"harmonic_h{h:02d}", None, lim, 0.95, 600) for h, lim in HARMONIC_LIMITS_PCT.items()]


def _limits_sql() -> str:
    rows = []
    for p, lo, hi, share, sec in LIMITS:
        lo_s = "NULL" if lo is None else repr(float(lo))
        rows.append(f"('{p}', {lo_s}::DOUBLE, {float(hi)!r}, {share!r}, {sec})")
    return "SELECT * FROM (VALUES " + ", ".join(rows) + ") t(param, lo, hi, required_share, interval_s)"


def _values_sql() -> str:
    """All evaluation values in one long view: meter_id, ts_utc, param, phase, value, valid, flagged."""
    return f"""
    -- 1) supply voltage magnitude: 10 min mean of U L-N (collector avg of 1 s values)
    SELECT meter_id, ts_utc, p.param, regexp_extract(signal, 'u_l([123])n_v', 1) AS phase,
           avg AS value, n >= {MIN_N_10MIN_FROM_1S} AS valid,
           -- flagged: a 1 s value of this phase outside 90..110 % Un (dip / swell in the interval)
           (min < {0.9 * UN} OR max > {1.1 * UN}) AS flagged
    FROM pq_10min, (VALUES ('voltage_95'), ('voltage_100')) p(param)
    WHERE regexp_matches(signal, '^u_l[123]n_v$')

    UNION ALL
    -- 2) frequency: 10 s means built from the 1 s f_hz values, aligned to the clock
    SELECT meter_id, ts10 AS ts_utc, p.param, '-' AS phase, value, valid, FALSE AS flagged
    FROM (
        SELECT meter_id, time_bucket(INTERVAL 10 second, ts_utc) AS ts10,
               avg(value) AS value, count(value) >= {MIN_N_10S_FROM_1S} AS valid
        FROM pq_1s WHERE signal = 'f_hz' GROUP BY ALL
    ), (VALUES ('frequency_995'), ('frequency_100')) p(param)

    UNION ALL
    -- 3) voltage unbalance (10 s values averaged to 10 min by the collector)
    SELECT meter_id, ts_utc, 'unbalance', '-', avg, n >= {MIN_N_10MIN_FROM_10S}, FALSE
    FROM pq_10min WHERE signal = 'u_unbalance_pct'

    UNION ALL
    -- 4) THD-U as reported by the meter
    SELECT meter_id, ts_utc, 'thd_u_meter', regexp_extract(signal, 'thd_u_l([123])_pct', 1),
           avg, n >= {MIN_N_10MIN_FROM_1S}, FALSE
    FROM pq_10min WHERE regexp_matches(signal, '^thd_u_l[123]_pct$')

    UNION ALL
    -- 5) individual harmonics in % of the fundamental, and THD over orders 2..40
    SELECT meter_id, ts_utc, param, phase, value, valid, FALSE FROM (
        WITH h AS (
            SELECT meter_id, ts_utc,
                   regexp_extract(signal, '^u_l([123])n_h(\\d\\d)_v$', 1) AS phase,
                   TRY_CAST(regexp_extract(signal, '^u_l([123])n_h(\\d\\d)_v$', 2) AS INTEGER) AS ord,
                   avg AS v, n
            FROM pq_10min WHERE regexp_matches(signal, '^u_l[123]n_h\\d\\d_v$')
        ), f AS (SELECT meter_id, ts_utc, phase, v AS v1, n AS n1 FROM h WHERE ord = 1)
        SELECT h.meter_id, h.ts_utc, printf('harmonic_h%02d', h.ord) AS param, h.phase,
               100 * h.v / NULLIF(f.v1, 0) AS value,
               h.n >= {MIN_N_10MIN_FROM_60S} AND f.n1 >= {MIN_N_10MIN_FROM_60S} AS valid
        FROM h JOIN f USING (meter_id, ts_utc, phase) WHERE h.ord BETWEEN 2 AND 25
        UNION ALL
        SELECT h.meter_id, h.ts_utc, 'thd_u_h2_40', h.phase,
               100 * sqrt(sum(h.v * h.v)) / NULLIF(any_value(f.v1), 0),
               bool_and(h.n >= {MIN_N_10MIN_FROM_60S}) AND count(*) = 39
        FROM h JOIN f USING (meter_id, ts_utc, phase) WHERE h.ord BETWEEN 2 AND 40
        GROUP BY ALL
    )
    """


def _register_weeks(con):
    """Table en50160_weeks(week_local DATE, start_utc, end_utc, week_seconds): local Monday 00:00
    to next Monday 00:00 in Europe/Berlin, as naive UTC. Done in Python so that DuckDB needs no
    ICU extension (not always downloadable on the lab / team PCs)."""
    lo, hi = con.execute("SELECT min(ts_utc), max(ts_utc) FROM pq_10min").fetchall()[0]
    tz = ZoneInfo(TZ)
    d = lo.replace(tzinfo=timezone.utc).astimezone(tz).date()
    d -= timedelta(days=d.weekday())
    rows = []
    while True:
        s_loc = datetime(d.year, d.month, d.day, tzinfo=tz)
        e = d + timedelta(days=7)
        e_loc = datetime(e.year, e.month, e.day, tzinfo=tz)
        s_utc = s_loc.astimezone(timezone.utc).replace(tzinfo=None)
        e_utc = e_loc.astimezone(timezone.utc).replace(tzinfo=None)
        rows.append((d, s_utc, e_utc, (e_utc - s_utc).total_seconds()))
        if e_utc > hi:
            break
        d = e
    weeks = pd.DataFrame(rows, columns=["week_local", "start_utc", "end_utc", "week_seconds"])
    con.register("en50160_weeks_df", weeks)
    con.execute("CREATE OR REPLACE TEMP TABLE en50160_weeks AS SELECT * FROM en50160_weeks_df")


def weekly_table(con, exclude_flagged: bool = False):
    """Weekly EN 50160 table. exclude_flagged: drop 10 min voltage intervals that contain a
    1 s value outside 90..110 % Un (rough stand-in for IEC 61000-4-30 flagging). Default False
    (decided 28 Nov), see rules document section 4.3."""
    _register_weeks(con)
    flag_filter = "WHERE NOT v.flagged" if exclude_flagged else ""
    sql = f"""
    WITH v AS ({_values_sql()}),
    lim AS ({_limits_sql()}),
    vw AS (
        SELECT v.*, w.week_local, w.week_seconds
        FROM v JOIN en50160_weeks w ON v.ts_utc >= w.start_utc AND v.ts_utc < w.end_utc
        {flag_filter}
    ),
    agg AS (
        SELECT week_local, meter_id, param, phase,
               count(*) FILTER (WHERE valid AND value IS NOT NULL)                   AS n_valid,
               count(*) FILTER (WHERE valid AND flagged)                             AS n_flagged,
               count(*) FILTER (WHERE valid AND value IS NOT NULL
                                AND value <= hi AND (lo IS NULL OR value >= lo))     AS n_inside,
               min(value) FILTER (WHERE valid)                                       AS v_min,
               quantile_cont(value, 0.05) FILTER (WHERE valid)                       AS p05,
               quantile_cont(value, 0.95) FILTER (WHERE valid)                       AS p95,
               max(value) FILTER (WHERE valid)                                       AS v_max,
               any_value(lo) AS lo, any_value(hi) AS hi,
               any_value(required_share) AS required_share, any_value(interval_s) AS interval_s,
               any_value(week_seconds) AS week_seconds
        FROM vw JOIN lim USING (param)
        GROUP BY ALL
    )
    SELECT week_local AS week_start, meter_id, param, phase, lo, hi, required_share,
           n_valid, n_flagged,
           -- expected intervals in this local week (1008 for 10 min, 1002/1014 in DST weeks)
           week_seconds / interval_s                                       AS n_expected,
           n_valid / (week_seconds / interval_s)                           AS coverage,
           n_inside / NULLIF(n_valid, 0)                                   AS share_inside,
           v_min, p05, p95, v_max,
           CASE WHEN n_valid = 0 OR coverage < {MIN_WEEK_COVERAGE} THEN 'NO_DATA'
                WHEN share_inside >= required_share THEN 'PASS'
                ELSE 'FAIL' END                                            AS verdict
    FROM agg
    ORDER BY week_start, meter_id, param, phase
    """
    return con.execute(sql).df()


def meter_summary(weekly):
    """One row per (week, meter, parameter): FAIL if any phase fails, else NO_DATA if any phase
    has too little data, else PASS (decided 28 Nov). Also gives the worst phase's p95 / max."""
    rank = {"PASS": 0, "NO_DATA": 1, "FAIL": 2}
    w = weekly.assign(_r=weekly["verdict"].map(rank))
    g = w.groupby(["week_start", "meter_id", "param"], as_index=False)
    out = g.agg(verdict_rank=("_r", "max"), min_share_inside=("share_inside", "min"),
                min_coverage=("coverage", "min"), p95_max=("p95", "max"), v_max=("v_max", "max"),
                v_min=("v_min", "min"), n_flagged=("n_flagged", "sum"))
    out["verdict"] = out.pop("verdict_rank").map({v: k for k, v in rank.items()})
    return out


def event_list(con, min_duration_s: int = 1):
    """Indicative voltage events from 1 s values (EN 50160 gives no limits, only statistics).
    dip: U < 90 % Un, swell: U > 110 % Un, interruption: all three phases < 5 % Un.
    Events shorter than about 1 s are NOT seen, and the depth is underestimated, because one
    1 s value averages over the whole second (see rules document section 5)."""
    sql = f"""
    WITH u AS (
        SELECT meter_id, ts_utc,
               max(value) FILTER (WHERE signal='u_l1n_v') AS u1,
               max(value) FILTER (WHERE signal='u_l2n_v') AS u2,
               max(value) FILTER (WHERE signal='u_l3n_v') AS u3
        FROM pq_1s WHERE regexp_matches(signal, '^u_l[123]n_v$') GROUP BY ALL
    ), s AS (
        SELECT *, CASE
            WHEN greatest(u1,u2,u3) < {0.05 * UN} THEN 'interruption'
            WHEN least(u1,u2,u3)    < {0.90 * UN} THEN 'dip'
            WHEN greatest(u1,u2,u3) > {1.10 * UN} THEN 'swell'
            END AS state
        FROM u
    ), g AS (   -- gaps and islands: a new event starts when the state changes or a second is missing
        SELECT *, sum(CASE WHEN state IS DISTINCT FROM prev_state
                            OR ts_utc - prev_ts > INTERVAL 2 second THEN 1 ELSE 0 END)
                  OVER (PARTITION BY meter_id ORDER BY ts_utc) AS grp
        FROM (SELECT *, lag(state) OVER w AS prev_state, lag(ts_utc) OVER w AS prev_ts
              FROM s WINDOW w AS (PARTITION BY meter_id ORDER BY ts_utc))
    )
    SELECT meter_id, state AS event, min(ts_utc) AS start_utc,
           count(*) AS duration_s,
           least(min(u1), min(u2), min(u3)) AS u_min_v,
           greatest(max(u1), max(u2), max(u3)) AS u_max_v,
           round(100 * least(min(u1), min(u2), min(u3)) / {UN}, 1) AS residual_pct_un
    FROM g WHERE state IS NOT NULL
    GROUP BY meter_id, state, grp
    HAVING count(*) >= {min_duration_s}
    ORDER BY start_utc
    """
    return con.execute(sql).df()
