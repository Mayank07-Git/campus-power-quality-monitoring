"""Take what your team needs out of the common day files (common_YYYY-MM-DD.db) and write CSV.

  python extract.py data --list
  python extract.py data --meters R3105 --signals p_l1_w,q_l1_var,thd_i_l1_pct --rate raw --from 2026-12-01 --to 2026-12-07
  python extract.py data --meters all --signals "u_*n_v,thd_u_*" --rate 10min --stats avg,max
  python extract.py data --signals "i_l1_h*" --rate 10min                   (current harmonics of L1, in A)

--rate raw     every reading as recorded: core + fast values 1 s, slow 10 s, harmonics 60 s.
               One file per meter and plan, e.g. R3105_fast_raw.csv
--rate 1min    / 10min: averages (and with --stats also min, max, n). One file per meter.
--from / --to  local dates (Europe/Berlin = the lab PC's clock), both included.
--signals      short names, comma separated, wildcards * and ? allowed. Default: everything.
--format       csv (default) or parquet (needs pandas + pyarrow on your laptop).
Times in every file: ts_utc and ts_local. Plain Python; only parquet needs pandas.
"""
import argparse
import csv
import datetime as dt
import fnmatch
import glob
import os
import sqlite3
import sys
import time

from janitza_map import canonical
from store import unpack

UTC = dt.timezone.utc


def iso_utc(ts):
    return dt.datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def iso_local(ts):
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def day_files(folder, d_from, d_to):
    files = sorted(glob.glob(os.path.join(folder, "common_*.db")))
    keep = []
    for f in files:
        day = os.path.basename(f)[7:17]
        if d_from and day < (dt.date.fromisoformat(d_from) - dt.timedelta(days=1)).isoformat():
            continue
        if d_to and day > d_to:
            continue
        keep.append(f)
    return keep


def bounds(d_from, d_to):
    lo = time.mktime(dt.date.fromisoformat(d_from).timetuple()) if d_from else 0
    hi = time.mktime((dt.date.fromisoformat(d_to) + dt.timedelta(days=1)).timetuple()) if d_to else 1e12
    return lo, hi


def open_ro(path):
    return sqlite3.connect("file:%s?mode=ro" % os.path.abspath(path).replace("\\", "/"), uri=True)


def wanted(name, patterns):
    return not patterns or any(fnmatch.fnmatchcase(name, p) for p in patterns)


def list_signals(files):
    seen = {}
    meters, days = set(), []
    for f in files:
        c = open_ro(f)
        days.append(os.path.basename(f)[7:17])
        meters.update(r[0] for r in c.execute("select distinct meter from samples"))
        meta = dict(c.execute("select key, value from meta"))
        for plan, name, unit, path, addr in c.execute("select plan, name, unit, path, address from layouts order by plan, idx"):
            name = canonical(name)
            seen.setdefault((plan, name), (unit, path, addr, meta.get("interval_%s_s" % plan, "?")))
        c.close()
    print("Days (UTC): %s" % (", ".join(days) or "none"))
    print("Meters: %s\n" % ", ".join(sorted(meters)))
    print("%-10s %-24s %-5s %6s  %6s  %s" % ("plan", "name", "unit", "addr", "every", "Janitza browse path"))
    for (plan, name), (unit, path, addr, iv) in sorted(seen.items(), key=lambda x: (x[0][0], x[1][2])):
        print("%-10s %-24s %-5s %6s  %5ss  %s" % (plan, name, unit, addr, iv.replace(".0", ""), path))


def export_raw(files, meters, patterns, lo, hi, out):
    # pass 1: which columns each (meter, plan) file gets
    cols = {}
    for f in files:
        c = open_ro(f)
        for layout, plan in c.execute("select distinct layout, plan from layouts"):
            names = [canonical(r[0]) for r in c.execute("select name from layouts where layout=? order by idx", (layout,))]
            for m in [r[0] for r in c.execute("select distinct meter from samples where layout=?", (layout,))]:
                if meters and m not in meters:
                    continue
                lst = cols.setdefault((m, plan), [])
                lst.extend(n for n in names if wanted(n, patterns) and n not in lst)
        c.close()
    writers, written = {}, {}
    try:
        for f in files:
            c = open_ro(f)
            layouts = {}
            for layout, plan in c.execute("select distinct layout, plan from layouts"):
                layouts[layout] = (plan, [canonical(r[0]) for r in c.execute("select name from layouts where layout=? order by idx", (layout,))])
            for meter, layout, ts_ms, lat, blob in c.execute(
                    "select meter, layout, ts_ms, latency_ms, data from samples where ts_ms >= ? and ts_ms < ? order by meter, layout, ts_ms",
                    (int(lo * 1000), int(hi * 1000))):
                plan, names = layouts[layout]
                key = (meter, plan)
                if key not in cols or not cols[key]:
                    continue
                if key not in writers:
                    path = os.path.join(out, "%s_%s_raw.csv" % key)
                    fh = open(path, "w", newline="", encoding="utf-8")
                    w = csv.writer(fh)
                    w.writerow(["ts_utc", "ts_local", "latency_ms"] + cols[key])
                    writers[key] = (fh, w, path)
                    written[path] = 0
                vals = dict(zip(names, unpack(blob)))
                ts = ts_ms / 1000.0
                row = [iso_utc(ts), iso_local(ts), lat]
                for n in cols[key]:
                    v = vals.get(n)
                    row.append("" if v is None or v != v else "%.7g" % v)
                writers[key][1].writerow(row)
                written[writers[key][2]] += 1
            c.close()
    finally:
        for fh, _w, _p in writers.values():
            fh.close()
    return written


def export_agg(files, meters, patterns, lo, hi, out, rate, stats):
    table = "agg_" + rate
    data, order = {}, {}
    for f in files:
        c = open_ro(f)
        for i, (name,) in enumerate(c.execute("select name from layouts order by plan, idx")):
            order.setdefault(canonical(name), len(order))
        for meter, name, ts, avg, mn, mx, n in c.execute(
                "select meter, name, ts, avg, min, max, n from %s where ts >= ? and ts < ?" % table, (lo, hi)):
            name = canonical(name)
            if (meters and meter not in meters) or not wanted(name, patterns):
                continue
            row = data.setdefault(meter, {}).setdefault(ts, {})
            for s, v in (("avg", avg), ("min", mn), ("max", mx), ("n", n)):
                if s in stats:
                    row[name if s == "avg" and stats == ["avg"] else "%s_%s" % (name, s)] = v
        c.close()
    written = {}
    for meter, rows in sorted(data.items()):
        names = sorted({k for r in rows.values() for k in r}, key=lambda k: (order.get(k.rsplit("_", 1)[0], order.get(k, 1e9)), k))
        path = os.path.join(out, "%s_%s.csv" % (meter, rate))
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["ts_utc", "ts_local"] + names)
            for ts in sorted(rows):
                r = rows[ts]
                w.writerow([iso_utc(ts), iso_local(ts)] + ["" if r.get(k) is None else "%.7g" % r[k] for k in names])
        written[path] = len(rows)
    return written


def export_status(files, lo, hi, out):
    path = os.path.join(out, "status.csv")
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["ts_utc", "ts_local", "meter", "event", "detail"])
        for f in files:
            c = open_ro(f)
            for ts, meter, event, detail in c.execute("select ts, meter, event, detail from status where ts >= ? and ts < ? order by ts", (lo, hi)):
                w.writerow([iso_utc(ts), iso_local(ts), meter, event, detail])
            c.close()
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="common day files -> CSV for one team")
    ap.add_argument("folder", nargs="?", default="data")
    ap.add_argument("--list", action="store_true", help="show meters, days and all signal names")
    ap.add_argument("--meters", default="all", help="e.g. R3105,R3214 or all")
    ap.add_argument("--signals", default="", help="short names, wildcards allowed (default: all)")
    ap.add_argument("--rate", default="10min", choices=["raw", "1min", "10min"])
    ap.add_argument("--stats", default="avg", help="for 1min/10min: avg,min,max,n")
    ap.add_argument("--from", dest="d_from")
    ap.add_argument("--to", dest="d_to")
    ap.add_argument("--out", default="export")
    ap.add_argument("--format", default="csv", choices=["csv", "parquet"])
    a = ap.parse_args(argv)

    files = day_files(a.folder, a.d_from, a.d_to)
    if not files:
        print("No common_*.db files in %s for this period." % a.folder)
        return 2
    if a.list:
        list_signals(files)
        return 0
    meters = None if a.meters == "all" else set(a.meters.split(","))
    patterns = [p.strip() for p in a.signals.split(",") if p.strip()]
    lo, hi = bounds(a.d_from, a.d_to)
    os.makedirs(a.out, exist_ok=True)
    if a.rate == "raw":
        written = export_raw(files, meters, patterns, lo, hi, a.out)
    else:
        written = export_agg(files, meters, patterns, lo, hi, a.out, a.rate, [s.strip() for s in a.stats.split(",")])
    written[export_status(files, lo, hi, a.out)] = None
    if a.format == "parquet":
        import pandas as pd
        for path in [p for p in written if not p.endswith("status.csv")]:
            pd.read_csv(path).to_parquet(path[:-4] + ".parquet", index=False)
            os.remove(path)
            written[path[:-4] + ".parquet"] = written.pop(path)
    for path, n in written.items():
        print("%-40s %s" % (path, "" if n is None else "%d rows" % n))
    if all(n == 0 for n in written.values() if n is not None):
        print("Nothing matched. Check names with --list.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
