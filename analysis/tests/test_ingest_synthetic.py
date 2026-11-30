"""
Synthetic test for ingest.py + health_report.py, and en50160_weekly.py on the result.

The fake day files are written by the collector's OWN store.py (DayStore), so they have exactly
the real layout, and copied the way sciebo_upload.py does (SQLite backup API). Needs the
collector code: tests/collector_v1.0.3 (copies of store.py, janitza_map.py and extract.py from
common-collector v1.0.3), or pass --collector PATH. sciebo.ini is never read.

Scenario (2 meters, a subset of the signals):
  run 1  v1.0.2  27 Nov 18:28 -> 28 Nov 15:00 UTC   old harmonic names, 3 s gap at every minute
         R2115 offline 28 Nov 10:00-10:20 (both connections); 5 s dip to 190 V on R3105 L1 12:00:20
  run 2  v1.0.3  28 Nov 15:00 -> 29 Nov 09:00 UTC   new names, no gaps
         29 Nov is uploaded at 06:00 (partial) and again at 09:00 (grown) to test reloading
  voltage harmonic 63 is "refused" (NaN), as on the real meters
Run:  py tests\\test_ingest_synthetic.py      (exit code 0 = all checks passed, under 1 minute)
"""
import argparse
import sqlite3
import sys
import tempfile
import zipfile
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "ingest"))
sys.path.insert(0, str(HERE.parent / "en50160"))
import ingest            # noqa: E402
import health_report     # noqa: E402

METERS = ["R2115", "R3105"]
FAST = ["u_l1n_v", "u_l2n_v", "u_l3n_v", "f_hz", "p_l1_w"]
T = pd.Timestamp
RUN1 = (T("2026-11-27 18:28"), T("2026-11-28 15:00"))
RUN2 = (T("2026-11-28 15:00"), T("2026-11-29 09:00"))
OFF = (T("2026-11-28 10:00"), T("2026-11-28 10:20"))
DIP = T("2026-11-28 12:00:20")


def collector_code(arg):
    cands = [Path(arg)] if arg else [HERE / "collector_v1.0.3", HERE.parent / "common-collector",
                                     HERE.parent / "common-collector-v1.0.3.zip"]
    for c in cands:
        if c.is_dir() and (c / "store.py").exists():
            return c
        if c.is_file() and c.suffix == ".zip":
            out = Path(tempfile.mkdtemp(prefix="its_cc_"))
            with zipfile.ZipFile(c) as z:
                for n in z.namelist():   # only the code we need, never sciebo.ini
                    if n.endswith(("/store.py", "/janitza_map.py", "/extract.py")):
                        (out / Path(n).name).write_bytes(z.read(n))
            return out
    raise SystemExit("collector code not found: put common-collector or its zip next to this folder "
                     "or pass --collector PATH")


def epoch(t):
    return (t - T("1970-01-01")) / pd.Timedelta("1s")


def entries(names):
    return [{"name": n, "path": "test/" + n, "addr": 10000 + i, "fmt": "f", "type": "float", "unit": ""}
            for i, n in enumerate(names)]


def harmonic_names(new):
    u = [(f"u_l{p}n_h{o:02d}_v" if new else f"h_u_l{p}_{o - 1}") for p in "123" for o in range(1, 64)]
    i = [(f"i_{c}_h{2 * k + 1:02d}_a" if new else f"h_i_{c}_{k}") for c in ("l1", "l2", "l3", "n")
         for k in range(13)]
    return u + i


def harmonic_values():
    u = []
    for _p in "123":
        for o in range(1, 64):
            v = 230.0 if o == 1 else 230 * (0.04 if o == 5 else 0.01 if o == 3 else 0.001)
            u.append(float("nan") if o == 63 else v)       # order 63 refused by the meters
    i = [5.0 if k == 0 else 0.5 / (2 * k + 1) for _c in range(4) for k in range(13)]
    return u + i


def upload(lab: Path, src: Path, day: str):
    """Like sciebo_upload.snapshot: a clean copy with the SQLite backup API."""
    s = sqlite3.connect(str(lab / f"common_{day}.db"))
    d = sqlite3.connect(str(src / f"common_{day}.db"))
    s.backup(d)
    d.close()
    s.close()


def simulate_run(st, version, t0, t1, lab, src, upload_at, rng):
    """Feed one collector run into the collector's own DayStore, second by second."""
    plans = [st.Plan("fast", 1, entries(FAST)),
             st.Plan("slow", 10, entries(["u_unbalance_pct"])),
             st.Plan("harmonics", 60, entries(harmonic_names(version != "1.0.2")), agg=("10min",))]
    now = [epoch(t0)]
    store = st.DayStore(str(lab), plans, {"version": version},
                        min_free_gb=0, echo=lambda *a: None, clock=lambda: now[0])

    def status(ts, meter, event, detail):
        store.conn(st.day_of(ts)).execute("INSERT INTO status VALUES (?,?,?,?)", (ts, meter, event, detail))

    status(epoch(t0), "all", "start", f"version {version}, plans fast 5, slow 1, harmonics 244")
    for m in METERS:
        status(epoch(t0) + 0.5, m, "online", "139.6.51.x:502")
        status(epoch(t0) + 0.6, m, "online", "139.6.51.x:502 (harmonics connection)")
    hv = harmonic_values()
    for t in pd.date_range(t0, t1, freq="1s", inclusive="left"):
        ts = epoch(t)
        now[0] = ts
        for m in METERS:
            if m == "R2115" and OFF[0] <= t < OFF[1]:
                if t == OFF[0]:
                    status(ts + 1, m, "offline", "TimeoutError: timed out")
                    status(ts + 3, m, "offline", "TimeoutError: timed out")
                continue
            if m == "R2115" and t == OFF[1]:
                status(ts, m, "online", "139.6.51.92:502, back after 1200 s")
                status(ts + 2, m, "online", "139.6.51.92:502 (harmonics connection), back after 1200 s")
            if not (version == "1.0.2" and t.second < 3):          # v1.0.2: 3 s gap each minute
                u = list(231 + rng.normal(0, 1, 3))
                if m == "R3105" and DIP <= t < DIP + pd.Timedelta("5s"):
                    u[0] = 190.0
                vals = u + [50 + rng.normal(0, 0.02), 1000 + rng.normal(0, 50)]
                store._sample(m, "fast", ts + 0.004, 5.0, vals)
            if t.second % 10 == 5:
                store._sample(m, "slow", ts + 0.01, 6.0, [0.3])
            if t.second == 30:
                store._sample(m, "harmonics", ts, 3000.0, hv)
        if t.second == 59 and t.minute % 10 == 9:
            store._commit()
        if upload_at is not None and t + pd.Timedelta("1s") == upload_at:
            store._commit()
            upload(lab, src, st.day_of(ts))
    now[0] = epoch(t1) + 1000
    store._commit(force=True)
    for c in store.conns.values():
        c.commit()
        c.close()
    store.conns.clear()


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        check.failed = True


check.failed = False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--collector", help="common-collector folder or zip")
    a = ap.parse_args()
    cc = collector_code(a.collector)
    sys.path.insert(0, str(cc))
    import store as st
    import janitza_map as jm
    import extract

    work = Path(tempfile.mkdtemp(prefix="its_ingest_test_"))
    lab, src = work / "lab_data", work / "sciebo"
    src.mkdir()
    db = str(work / "its.duckdb")
    print(f"work folder: {work}\ncollector code: {cc}")
    rng = np.random.default_rng(7)

    print("\n0) the renaming is the same as the collector's")
    names = ["h_u_l1_0", "h_u_l3_4", "h_u_l2_62", "h_i_l1_1", "h_i_n_12", "h_i_l2_0_avg", "u_l1n_v",
             "u_l1n_h05_v", "i_l1_h03_a", "thd_u_l1_pct", "h_x_l1_1"]
    check(all(ingest.canonical(n) == jm.canonical(n) for n in names),
          "ingest.canonical == janitza_map.canonical on 11 test names")

    print("   writing day files with the collector's store.py (about 30 s) ...")
    simulate_run(st, "1.0.2", *RUN1, lab, src, None, rng)
    simulate_run(st, "1.0.3", *RUN2, lab, src, T("2026-11-29 06:00"), rng)
    upload(lab, src, "2026-11-27")      # finished days, uploaded complete
    upload(lab, src, "2026-11-28")

    print("\n1) first run")
    r1 = ingest.ingest(str(src), db)
    check(len(r1) == 3, "3 day files loaded")
    check([x["collector_versions"] for x in r1] == ["1.0.2", "1.0.3", "1.0.3"],
          "collector versions started in each file read from the start lines")
    check([x["old_harmonic_names"] for x in r1] == [True, True, False], "old names found on 27 and 28 Nov")

    print("\n2) second run, nothing changed")
    check(ingest.ingest(str(src), db) == [], "nothing loaded twice")

    print("\n3) sciebo replaces 29 Nov with a bigger copy -> only that day reloaded")
    con = duckdb.connect(db)
    before = con.execute("SELECT count(*) FROM raw WHERE file_day <> DATE '2026-11-29'").fetchone()[0]
    n_before = con.execute("SELECT readings FROM ingest_log WHERE file_day = DATE '2026-11-29'").fetchone()[0]
    con.close()
    upload(lab, src, "2026-11-29")       # the run went on until 09:00
    r3 = ingest.ingest(str(src), db)
    check(len(r3) == 1 and str(r3[0]["file_day"]) == "2026-11-29", "only 29 Nov reloaded")
    check(r3[0]["readings"] > n_before, f"29 Nov grew from {n_before:,} to {r3[0]['readings']:,} readings")
    con = duckdb.connect(db)
    after = con.execute("SELECT count(*) FROM raw WHERE file_day <> DATE '2026-11-29'").fetchone()[0]
    check(before == after, "other days untouched")
    dup = con.execute("""SELECT count(*) FROM (SELECT meter_id, plan, ts_utc, signal, count(*) c
                         FROM raw GROUP BY ALL HAVING c > 1)""").fetchone()[0]
    check(dup == 0, "no duplicate values")
    n29 = con.execute("SELECT count(*) FROM pq_1s WHERE ts_utc >= '2026-11-29'").fetchone()[0]
    check(n29 == 9 * 3600 * len(METERS) * len(FAST), f"29 Nov has 9 h of 1 s values ({n29:,})")

    print("\n4) values and names")
    v = con.execute("""SELECT avg(value), min(value), max(value) FROM pq_1s
                       WHERE signal = 'p_l1_w' AND meter_id = 'R3105'""").fetchone()
    check(abs(v[0] - 1000) < 2 and v[1] > 700 and v[2] < 1300, f"unpacked float32 values are sane (P avg {v[0]:.1f} W)")
    old = con.execute("SELECT count(*) FROM raw WHERE signal LIKE 'h\\_%' ESCAPE '\\'").fetchone()[0] + \
        con.execute("SELECT count(*) FROM agg WHERE signal LIKE 'h\\_%' ESCAPE '\\'").fetchone()[0]
    check(old == 0, "no old h_u_/h_i_ names left in raw or agg")
    h5 = con.execute("""SELECT file_day, round(avg(value), 3) FROM raw WHERE signal = 'u_l2n_h05_v'
                        GROUP BY 1 ORDER BY 1""").fetchall()
    check(len(h5) == 3 and all(x == 9.2 for _, x in h5), "u_l2n_h05_v = 9.2 V (4 %) on all 3 days, old and new")
    in3 = con.execute("SELECT count(DISTINCT file_day), min(value), max(value) FROM raw "
                      "WHERE signal = 'i_n_h03_a'").fetchone()
    check(in3[0] == 3 and abs(in3[1] - 0.5 / 3) < 1e-6 and abs(in3[2] - 0.5 / 3) < 1e-6,
          "h_i_n_1 became i_n_h03_a (3rd order of the neutral current) on all 3 days")
    h63 = con.execute("SELECT count(*) FROM raw WHERE signal = 'u_l1n_h63_v'").fetchone()[0]
    check(h63 == 0, "refused order 63 (NaN) left out")
    a10 = con.execute("SELECT max(n) FROM pq_10min WHERE signal = 'u_l1n_h05_v'").fetchone()[0]
    check(a10 == 10, "10 min harmonic averages have n = 10")

    print("\n5) same numbers as extract.py v1.0.3")
    out = work / "export"
    extract.main([str(src), "--meters", "R3105", "--signals", "u_l1n_h05_v,i_l1_h03_a,u_l1n_v",
                  "--rate", "10min", "--stats", "avg,n", "--out", str(out)])
    ex = pd.read_csv(out / "R3105_10min.csv")
    ex["ts_utc"] = pd.to_datetime(ex["ts_utc"]).dt.tz_convert(None)
    db10 = con.execute("""PIVOT (SELECT ts_utc, signal || '_avg' AS k, avg FROM pq_10min
        WHERE meter_id = 'R3105' AND signal IN ('u_l1n_h05_v', 'i_l1_h03_a', 'u_l1n_v'))
        ON k USING first(avg) ORDER BY ts_utc""").df()
    m = ex.merge(db10, on="ts_utc", suffixes=("_x", "_d"))
    same = len(m) == len(ex) == len(db10) and all(
        np.allclose(m[c + "_x"], m[c + "_d"], rtol=1e-6, equal_nan=True)
        for c in ("u_l1n_h05_v_avg", "i_l1_h03_a_avg", "u_l1n_v_avg"))
    check(same, f"10 min values identical to extract.py ({len(ex)} intervals, old and new names)")

    print("\n6) health report")
    t = health_report.health_tables(con, days=7)
    c = t["completeness"]

    def comp(day, meter, plan):
        r = c[(c.file_day.astype(str) == day) & (c.meter_id == meter) & (c.plan == plan)].iloc[0]
        return r.complete_running, r.complete_day
    run27, day27 = comp("2026-11-27", "R3105", "fast")
    check(abs(run27 - 57 / 60) < 0.002, f"27 Nov fast while running = {run27:.4f} (expected 0.95)")
    check(abs(day27 - 332 * 57 / 86400) < 0.001, f"27 Nov fast of a full day = {day27:.4f}")
    run28, _ = comp("2026-11-28", "R2115", "fast")
    exp28 = (15 * 3600 * 57 / 60 - 1200 * 57 / 60 + 9 * 3600) / 86400
    check(abs(run28 - exp28) < 0.001, f"28 Nov R2115 fast = {run28:.4f} (expected {exp28:.4f})")
    check(set(c.meter_id) >= set(health_report.METERS), "all five released meters listed")
    check(c[(c.meter_id == "R3236")].complete_running.max() == 0, "meter with no data shows 0 %")
    g = t["gaps"]
    big = g[(g.meter_id == "R2115") & (g.plan == "fast")]
    check(len(big) == 1 and big.iloc[0].missing_s >= 1199, "R2115 20 min gap listed once")
    check(len(g[g.plan == "harmonics"]) == 1, "harmonics gap only during the outage")
    sg = t["small_gaps"]
    check(sg[(sg.meter_id == "R3105") & (sg.plan == "fast")].small_gaps.sum() > 1000,
          "v1.0.2 3 s gaps counted as small gaps")
    o = t["outages"]
    check(len(o) == 2 and set(o.connection) == {"main", "harmonics"} and (o.duration_s == 1200).all(),
          "two outages of 20 min (main + harmonics connection)")
    path = health_report.write_report(con, str(work / "health"), days=7)
    check(path.exists() and path.stat().st_size > 2000, f"HTML report written: {path}")

    print("\n7) en50160_weekly.py runs on the DuckDB result")
    import en50160_weekly as en
    w = en.weekly_table(con)
    check(len(w) > 0, f"weekly table: {len(w)} rows")
    h = w[(w.param == "harmonic_h05") & (w.meter_id == "R3105")]
    check(len(h) and abs(h.p95.iloc[0] - 4.0) < 1e-4, "harmonic_h05 p95 = 4.0 % (old names included)")
    check(set(w.verdict) == {"NO_DATA"}, "verdict NO_DATA (only 2.6 days, below 90 % week coverage)")
    ev = en.event_list(con)
    d = ev[(ev.meter_id == "R3105") & (ev.event == "dip")]
    check(len(d) == 1 and d.duration_s.iloc[0] == 5, "5 s dip on R3105 found by event_list")
    con.close()

    print("\nRESULT:", "FAILED" if check.failed else "all checks passed")
    sys.exit(1 if check.failed else 0)


if __name__ == "__main__":
    main()
