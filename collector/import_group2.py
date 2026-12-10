"""Convert group 2's day package (pq_seconds_YYYY-MM-DD.zip, their collector "1s-1.8") into our day file format.

Used once to fill our gap of 3-7 Dec 2026 with group 2's recording (with their consent). The result is a normal
common_YYYY-MM-DD.db (same layouts, value names, 1-min/10-min averages, status, latest) that the dashboard,
ingest.py, extract.py and day_zip.py read like any other day, plus the matching campus_day_YYYY-MM-DD.zip.
Every converted file says where the data comes from: meta keys source / source_file / converted_utc,
a status row "imported", and a SOURCE line in the zip README.

Both collectors read the same 310 registers of the same meters (66 + 52 + 192 values), so the values are matched
by register address, not by name. Nothing is estimated: a value group 2 didn't deliver stays NaN, a second
without a reading stays missing.

  python import_group2.py pq_seconds_2026-12-04.zip --template ~/its_mirror/common_2026-12-07.db --out ~/g2_converted

--template = any of OUR day files written by collector v1.5 or newer (it supplies the exact layouts).
Read-only on all inputs; writes only into --out (never into the synced sciebo folder: upload the results by hand).
Needs pandas and numpy.
"""
import argparse
import csv
import datetime as dt
import io
import os
import sqlite3
import sys
import zipfile

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import day_zip  # noqa: E402
import store  # noqa: E402

METERS = {"UMG 2.115": "R2115", "UMG 2.239": "R2239", "UMG 3.105": "R3105", "UMG 3.214": "R3214",
          "UMG 3.236": "R3236"}                     # only the five released meters; anything else is dropped
TABLES = {"fast": "main_1s", "iharm": "harmonics_i", "harmonics": "harmonics_u"}   # our plan -> their CSV
AGG = {"fast": (60, 600), "iharm": (600,), "harmonics": (600,)}                  # as in campus_collector.py


def read_template(path):
    """Our layouts (plan -> list of rows in idx order) and meter names from one of our v1.5 day files.
    Read from a private copy, so the template may also sit in the synced sciebo folder (opening it there
    would create .db-wal/.db-shm files that the sciebo client uploads)."""
    if not os.path.isfile(path):
        raise SystemExit("Template not found: %s\nUse one of our day files from 7 Dec 2026 or later, e.g. "
                         "\"$SRC/common_2026-12-09.db\" (the synced sciebo folder) or ~/its_mirror/common_2026-12-09.db."
                         % path)
    import shutil
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    shutil.copyfile(path, tmp)
    con = sqlite3.connect(tmp)
    try:
        lay = {}
        for row in con.execute("SELECT layout, plan, idx, name, path, address, type, unit FROM layouts ORDER BY plan, idx"):
            lay.setdefault(row[1], []).append(row)
        info = con.execute("SELECT meter, path, value FROM info").fetchall()
        version = dict(con.execute("SELECT key, value FROM meta")).get("version", "")
    finally:
        con.close()
        os.remove(tmp)
    missing = [p for p in TABLES if p not in lay]
    if missing:
        raise SystemExit("Template %s has no plan(s) %s: use a day file from collector v1.5 or newer."
                         % (path, ", ".join(missing)))
    for p, rows in lay.items():
        if len({r[0] for r in rows}) != 1:
            raise SystemExit("Template %s has more than one layout for plan %s (a day with a collector update): "
                             "use another day as template." % (path, p))
    return lay, info, version


def open_package(path):
    z = zipfile.ZipFile(path)
    names = z.namelist()

    def member(name):
        hits = [n for n in names if n.endswith("/" + name) or n == name]
        if not hits:
            raise SystemExit("%s: %s not found" % (path, name))
        return hits[0]
    meta = {r["key"]: r["value"] for r in csv.DictReader(io.TextIOWrapper(z.open(member("meta.csv")), "utf-8"))}
    signals = list(csv.DictReader(io.TextIOWrapper(z.open(member("signals.csv")), "utf-8")))
    return z, member, meta, signals


def column_map(lay, signals):
    """our plan -> their CSV column for each of our positions (matched by register)."""
    out = {}
    for plan, table in TABLES.items():
        theirs = {int(s["register"]): s for s in signals if s["table"] == table}
        cols = []
        for (_layout, _plan, _idx, name, _path, addr, typ, _unit) in lay[plan]:
            s = theirs.get(int(addr))
            if s is None:
                raise SystemExit("group 2 has no register %s (%s) in %s: formats don't match" % (addr, name, table))
            if (s.get("format") or "f") != {"float": "f", "double": "d"}.get(typ, typ):
                raise SystemExit("register %s: type %s here, %s in group 2's file" % (addr, typ, s.get("format")))
            cols.append(s["csv_column"])
        out[plan] = cols
    return out


def load_table(z, member, table, cols, day_start):
    usecols = ["meter", "ts", "lag_ms"] + cols
    df = pd.read_csv(z.open(member(table + ".csv")), usecols=usecols, dtype={c: "float64" for c in cols},
                     na_values=["", "nan", "NaN"], keep_default_na=True)
    df = df[df["meter"].isin(METERS)]
    df["meter"] = df["meter"].map(METERS)
    df = df[(df["ts"] >= day_start) & (df["ts"] < day_start + 86400)]
    df = df.drop_duplicates(["meter", "ts"], keep="last").sort_values(["ts", "meter"]).reset_index(drop=True)
    vals = df[cols].to_numpy(dtype="float64").astype("<f4")      # the meters' own 32-bit precision, as we store it
    return df[["meter", "ts", "lag_ms"]], vals


def aggregates(keys, vals, names, size):
    """avg/min/max/n per meter, name and bucket of `size` seconds; NaN skipped (as store.py does)."""
    f = pd.DataFrame(vals.astype("float64"), columns=names)
    f[~np.isfinite(f)] = np.nan
    f["meter"] = keys["meter"].to_numpy()
    f["bucket"] = (keys["ts"].to_numpy() // size * size).astype("int64")
    g = f.groupby(["meter", "bucket"])
    parts = {k: getattr(g, k)() for k in ("mean", "min", "max", "count")}
    long = pd.concat({k: v.stack(future_stack=True) for k, v in parts.items()}, axis=1).reset_index()
    long.columns = ["meter", "ts", "name", "avg", "min", "max", "n"]
    long = long[long["n"] > 0]
    return [(m, n, int(t), float(a), float(lo), float(hi), int(c))
            for m, t, n, a, lo, hi, c in long[["meter", "ts", "name", "avg", "min", "max", "n"]].itertuples(index=False)]


def latest(keys, vals, names):
    f = pd.DataFrame(vals.astype("float64"), columns=names)
    f[~np.isfinite(f)] = np.nan
    f["meter"] = keys["meter"].to_numpy()
    f["ts"] = keys["ts"].to_numpy()
    out = []
    for m, g in f.groupby("meter"):
        for n in names:
            s = g[n].dropna()
            if len(s):
                out.append((m, n, float(g["ts"].loc[s.index[-1]]), float(s.iloc[-1])))
    return out


def convert(package, template, out_dir, force=False, echo=print):
    lay, info_rows, tversion = read_template(template)
    z, member, gmeta, signals = open_package(package)
    day = gmeta.get("day_utc")
    if not day:
        raise SystemExit("%s: meta.csv has no day_utc" % package)
    day_start = dt.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()
    os.makedirs(out_dir, exist_ok=True)
    final = os.path.join(out_dir, "common_%s.db" % day)
    if os.path.exists(final) and not force:
        raise SystemExit("%s exists (use --force to replace it)" % final)
    part = final + ".part"
    if os.path.exists(part):
        os.remove(part)
    cmap = column_map(lay, signals)

    con = sqlite3.connect(part)
    con.execute("PRAGMA journal_mode=DELETE")        # no -wal/-shm files for readers (see sciebo_upload.snapshot)
    con.executescript(store.SCHEMA)
    for rows in lay.values():
        con.executemany("INSERT INTO layouts VALUES (?,?,?,?,?,?,?,?)", rows)
    counts, first_ts, last_ts, all_latest = {}, None, None, []
    for plan in ("fast", "iharm", "harmonics"):
        layout = lay[plan][0][0]
        names = [r[3] for r in lay[plan]]
        keys, vals = load_table(z, member, TABLES[plan], cmap[plan], day_start)
        echo("  %-9s %8d readings" % (plan, len(keys)))
        con.executemany("INSERT OR REPLACE INTO samples VALUES (?,?,?,?,?)",
                        ((m, layout, int(round(t * 1000)), float(lag) if lag == lag else None, vals[i].tobytes())
                         for i, (m, t, lag) in enumerate(keys.itertuples(index=False))))
        for size in AGG[plan]:
            table = "agg_1min" if size == 60 else "agg_10min"
            con.executemany("INSERT OR REPLACE INTO %s VALUES (?,?,?,?,?,?,?)" % table, aggregates(keys, vals, names, size))
        all_latest += latest(keys, vals, names)
        for m, n in keys.groupby("meter").size().items():
            counts["%s/%s" % (m, plan)] = int(n)
        if len(keys):
            first_ts = min(first_ts or keys["ts"].min(), keys["ts"].min())
            last_ts = max(last_ts or keys["ts"].max(), keys["ts"].max())
        con.commit()
    best = {}
    for m, n, t, v in all_latest:
        if (m, n) not in best or t >= best[(m, n)][0]:
            best[(m, n)] = (t, v)
    con.executemany("INSERT OR REPLACE INTO latest VALUES (?,?,?,?)", [(m, n, t, v) for (m, n), (t, v) in best.items()])

    # status: group 2's events of this day, marked as theirs, plus one row that says this day is imported
    st = pd.read_csv(z.open(member("status.csv")))
    st = st[(st["ts"] >= day_start) & (st["ts"] < day_start + 86400)]
    rows = [(float(first_ts or day_start), "all", "imported",
             "data of this day converted from group 2's collector (%s), file %s"
             % (gmeta.get("version", "?"), os.path.basename(package)))]
    for r in st.itertuples(index=False):
        meter = METERS.get(r.meter)
        if meter is None and r.meter in ("all", "", None):
            meter = "all"
        if meter is None:
            continue                                  # events of meters that are not released
        rows.append((float(r.ts), meter, str(r.event), "group 2 %s: %s" % (r.connection, r.detail)))
    con.executemany("INSERT INTO status VALUES (?,?,?,?)", rows)
    ts_info = float(last_ts or day_start)
    con.executemany("INSERT OR REPLACE INTO info VALUES (?,?,?,?)", [(m, p, v, ts_info) for m, p, v in info_rows])

    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    meta = {
        "collector": "common_collector",
        "version": "%s (converted)" % tversion,
        "day_utc": day,
        "group": "1",
        "interval_fast_s": "1.0", "interval_iharm_s": "1.0", "interval_harmonics_s": "60.0",
        "started_utc": gmeta.get("started_utc", ""),
        "source": "recorded by group 2's collector (%s), converted to the common format by import_group2.py; "
                  "used with group 2's consent" % gmeta.get("version", "?"),
        "source_file": os.path.basename(package),
        "converted_utc": now,
    }
    con.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", sorted(meta.items()))
    con.commit()
    con.execute("VACUUM")
    con.close()
    os.replace(part, final)
    zpath, zcounts = day_zip.make(final, out_dir)
    return final, zpath, counts


def main(argv=None):
    ap = argparse.ArgumentParser(description="convert group 2's pq_seconds_YYYY-MM-DD.zip into our day file format")
    ap.add_argument("packages", nargs="+", help="group 2 day packages (pq_seconds_YYYY-MM-DD.zip)")
    ap.add_argument("--template", required=True, help="one of our day files from collector v1.5+ (gives the layouts)")
    ap.add_argument("--out", required=True, help="output folder (not the synced sciebo folder)")
    ap.add_argument("--force", action="store_true", help="replace existing output files")
    a = ap.parse_args(argv)
    out = os.path.abspath(os.path.expanduser(a.out))
    for p in a.packages:
        print(os.path.basename(p))
        db, zp, counts = convert(os.path.expanduser(p), os.path.expanduser(a.template), out, a.force)
        print("  -> %s (%.0f MB), %s (%.0f MB)" % (db, os.path.getsize(db) / 1e6, zp, os.path.getsize(zp) / 1e6))
        for k in sorted(counts):
            print("     %-16s %6d" % (k, counts[k]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
