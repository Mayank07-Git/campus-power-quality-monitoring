"""Daily zip of a day file, as CSV for everyone (Excel, any tool): campus_day_YYYY-MM-DD.zip.

  py day_zip.py data/common_2026-12-08.db                  -> export/campus_day_2026-12-08.zip
  py day_zip.py data/common_2026-12-08.db --out <folder>

The collector makes it by itself (day_zip = yes in sciebo.ini): every hour for today so far
(day_zip_hourly = yes) and once complete after the UTC day. Inside, folder campus_day_YYYY-MM-DD/:

  <meter>_1s.csv          every 1-s reading of plan fast (66 values: U, I, P, Q1, S, D, cos phi, f, THD, ...)
  <meter>_iharm_1s.csv    current harmonics every 1 s, by order: i_l1_h01_a ... i_n_h25_a
  <meter>_uharm_60s.csv   voltage harmonics every 60 s, by order: u_l1n_h01_v ... u_l3n_h64_v
  <meter>_extra_1s.csv    only if [extra] values are recorded (e.g. PE current)
  <meter>_10s.csv, <meter>_iharm_60s.csv   only in days before 7 Dec 2026 (older reading plan)
  status.csv              start, online, offline, refused values, uploads
  values.csv              every value name: unit, plan, Janitza path, register
  README.txt              what is inside, completeness per meter and file

Columns of the data files: time_utc, time_berlin, read_ms (how long the meter took), then one column
per value with our names (as in the day file). NaN = the meter did not deliver that value, never 0.
Plain Python, no extra packages; streams from SQLite, so little memory. Reads the day file read-only.
"""
import argparse
import csv
import datetime as dt
import io
import math
import os
import sqlite3
import struct
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from janitza_map import canonical  # noqa: E402

from berlin_time import to_berlin  # noqa: E402  (works without the tzdata package)

# plan(s) in the day file -> file name part and step in seconds
PARTS = [("1s", ("core", "fast"), 1), ("10s", ("slow",), 10), ("iharm_1s", ("iharm",), 1),
         ("iharm_60s", ("harmonics",), 60), ("uharm_60s", ("harmonics",), 60), ("extra_1s", ("extra",), 1)]
# 10s and iharm_60s exist only in day files before v1.3.0 (27 Nov - 6 Dec): there the 22 slow values were
# read every 10 s and the current harmonics every 60 s together with the voltage harmonics.


def _fmt(v):
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return "NaN"
    return "%.8g" % v


def _times(ts_ms):
    u = dt.datetime.fromtimestamp(ts_ms / 1000, dt.timezone.utc)
    return u.strftime("%Y-%m-%d %H:%M:%S"), to_berlin(u).strftime("%Y-%m-%d %H:%M:%S")


def _part_layouts(con, plans, part):
    """layouts of these plans; for 'harmonics' keep only voltage values (older files had current too)."""
    out = {}
    for layout, plan in con.execute("SELECT DISTINCT layout, plan FROM layouts"):
        if plan not in plans:
            continue
        names = [canonical(n) for (n,) in con.execute("SELECT name FROM layouts WHERE layout = ? ORDER BY idx", (layout,))]
        if part == "uharm_60s":
            names = [n if n.startswith("u_") else None for n in names]
        elif part == "iharm_60s":
            names = [n if n.startswith("i_") else None for n in names]
        if any(names):
            out[layout] = names
    return out


def _columns(layouts, part):
    cols = []
    for names in layouts.values():
        for n in names:
            if n and n not in cols:
                cols.append(n)
    if part in ("iharm_1s", "iharm_60s", "uharm_60s"):
        cols.sort()                                   # by phase, then order (h01, h03, ...)
    return cols


def _write(z, name, header, rows):
    with z.open(name, "w", force_zip64=True) as raw:
        f = io.TextIOWrapper(raw, encoding="utf-8", newline="")
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        n = 0
        for r in rows:
            w.writerow(r)
            n += 1
        f.flush()
        f.detach()
    return n


def make(day_file, out_dir):
    """-> (zip path, {file name: rows}). Writes <out>.part first, so a broken run leaves no half zip."""
    day = os.path.basename(day_file)[len("common_"):-len(".db")]
    top = "campus_day_%s/" % day
    con = sqlite3.connect("file:%s?mode=ro" % os.path.abspath(day_file).replace("\\", "/"), uri=True)
    meters = [m for (m,) in con.execute("SELECT DISTINCT meter FROM samples ORDER BY meter")]
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "campus_day_%s.zip" % day)
    counts, lines = {}, []
    with zipfile.ZipFile(out + ".part", "w", zipfile.ZIP_DEFLATED) as z:
        for part, plans, step in PARTS:
            layouts = _part_layouts(con, plans, part)
            if not layouts:
                continue
            cols = _columns(layouts, part)
            pos = {c: i for i, c in enumerate(cols)}
            for meter in meters:
                def rows():
                    q = ("SELECT ts_ms, latency_ms, layout, data FROM samples WHERE meter = ? AND layout IN (%s) "
                         "ORDER BY ts_ms" % ",".join("?" * len(layouts)))
                    for ts_ms, lat, layout, blob in con.execute(q, [meter] + list(layouts)):
                        vals = struct.unpack("<%df" % (len(blob) // 4), blob)
                        row = [None] * len(cols)
                        for i, n in enumerate(layouts[layout]):
                            if n is not None and i < len(vals):
                                row[pos[n]] = vals[i]
                        yield list(_times(ts_ms)) + ["%.0f" % (lat or 0)] + [_fmt(v) for v in row]
                name = "%s_%s.csv" % (meter, part)
                n = _write(z, top + name, ["time_utc", "time_berlin", "read_ms"] + cols, rows())
                if n == 0:
                    continue
                counts[name] = n
                t0, t1 = con.execute("SELECT min(ts_ms), max(ts_ms) FROM samples WHERE meter = ? AND layout IN (%s)"
                                     % ",".join("?" * len(layouts)), [meter] + list(layouts)).fetchone()
                expected = int((t1 - t0) / 1000 // step) + 1
                lines.append("  %-24s %8d rows, %8d expected between first and last  (%6.2f %%)"
                             % (name, n, expected, 100.0 * n / expected))
        st = ([dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), m, e, d]
              for ts, m, e, d in con.execute("SELECT ts, meter, event, detail FROM status ORDER BY ts"))
        _write(z, top + "status.csv", ["time_utc", "meter", "event", "detail"], st)
        vals = con.execute("SELECT name, unit, plan, path, address FROM layouts GROUP BY name ORDER BY plan, min(idx)")
        _write(z, top + "values.csv", ["name", "unit", "plan", "janitza_path", "register"],
               ([canonical(n), u, p, path, a] for n, u, p, path, a in vals))
        meta = dict(con.execute("SELECT key, value FROM meta"))
        z.writestr(top + "README.txt", "\n".join([
            "Campus power data of %s (one UTC day: 00:00-24:00 UTC = 01:00-01:00 Berlin in winter)." % day,
            "Made from %s (common collector %s) at %s UTC."
            % (os.path.basename(day_file), meta.get("version", "?"),
               dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M")),
        ] + (["SOURCE: " + meta["source"]] if meta.get("source") else []) + [
            "",
            "<meter>_1s.csv         every 1-s reading (66 values)",
            "<meter>_iharm_1s.csv   current harmonics every 1 s, column names by order (i_l1_h03_a = 3rd)",
            "<meter>_uharm_60s.csv  voltage harmonics every 60 s, by order (u_l1n_h15_v = 15th = 750 Hz)",
            "status.csv             events of the collector; values.csv: unit, Janitza path, register per name",
            "Times: time_utc and time_berlin. read_ms: how long the meter took to answer.",
            "NaN = the meter did not deliver that value (never stored as 0). A missing row = no reading.",
            "",
            "Completeness"] + (lines or ["  no readings"])) + "\n")
    con.close()
    os.replace(out + ".part", out)
    return out, counts


def main(argv=None):
    ap = argparse.ArgumentParser(description="day file -> campus_day_YYYY-MM-DD.zip (CSV)")
    ap.add_argument("day_files", nargs="+")
    ap.add_argument("--out", default=os.path.join(HERE, "export"))
    a = ap.parse_args(argv)
    for f in a.day_files:
        out, counts = make(f, a.out)
        print("%s -> %s  (%d files, %d rows)" % (os.path.basename(f), out, len(counts), sum(counts.values())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
