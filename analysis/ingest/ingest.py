"""
ingest.py - load the common collector's day files (common_YYYY-MM-DD.db) into one DuckDB file.

ITS Case Study 1, version 0.2 (28 Nov 2026). Written against the collector's own store.py and
extract.py from common-collector v1.0.3.

What it does
  * Finds every common_YYYY-MM-DD.db in the sciebo-synced folder (one file per UTC day).
  * Loads only files that are new or changed since the last run. Today's file is replaced by a
    bigger copy every hour and a finished day is uploaded once more, complete; a changed file
    replaces that day's rows, so nothing is loaded twice.
  * Copies each file to a temp folder first and opens the copy read-only, so a file that sciebo
    is replacing at that moment can't break the run. A broken file is reported and skipped.
  * Unpacks the 1 s / 10 s / 60 s readings (store.py packs each reading as 32-bit floats, with
    the meaning of each position in the `layouts` table) into one long table.
  * Renames the old v1.0.0-1.0.2 harmonic names exactly like extract.py v1.0.3 does
    (janitza_map.canonical): h_u_l1_4 -> u_l1n_h05_v, h_i_l1_1 -> i_l1_h03_a.
  * Never touches the meters, the lab PC or the source files.

Day file (store.py v1.0.3)                       DuckDB result
  samples(meter, layout, ts_ms, latency_ms, data)  -> readings(meter_id, plan, ts_utc, latency_ms)
                                                      raw(meter_id, plan, ts_utc, signal, value)
  layouts(layout, plan, idx, name, path, ...)      -> signals(...)  (which name came from where)
  agg_1min / agg_10min(meter, name, ts, avg, ...)  -> agg(meter_id, rate, ts_utc, signal, avg, min, max, n)
  status(ts, meter, event, detail)                 -> status(meter_id, ts_utc, event, detail)
  meta(key, value), info(meter, path, value, ts)   -> file_meta, meter_info
  every table also has file_day (the UTC day of the source file); ingest_log has one row per file.
  ingest_log.collector_versions = versions STARTED in that file (a run that began the day before
  is not listed); old_harmonic_names = the file still had v1.0.0-1.0.2 names.
  VIEW pq_1s    = raw WHERE plan IN ('fast', 'core')   (meter_id, ts_utc, signal, value)
  VIEW pq_10min = agg WHERE rate = '10min'             (meter_id, ts_utc, signal, avg, min, max, n)
  VIEW pq_1min  = agg WHERE rate = '1min'
  pq_1s and pq_10min are exactly what ../en50160/en50160_weekly.py reads.
  All timestamps are naive UTC. Aggregate ts_utc = START of the interval (store.py: ts // size * size).
  Values that could not be read (NaN in the file) are left out of raw.

Usage (Windows: use py, not python)
  py ingest.py --src "C:\\Users\\<you>\\sciebo\\Lab Data for power quality" --db its.duckdb
  py ingest.py --src ... --db its.duckdb --plans fast,slow     (skip raw harmonics; 10 min harmonics stay)
  py ingest.py --inspect "...\\common_2026-11-28.db"           (print what is in one file)
Needs: pip install duckdb pandas numpy
"""
from __future__ import annotations

import argparse
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import date, datetime, timezone
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

VERSION = "0.2"
FILE_RE = re.compile(r"^common_(\d{4}-\d{2}-\d{2})\.db$")
CHUNK_ROWS = 100_000          # readings per chunk (x 35 values for fast, x 244 for harmonics)
REQUIRED = {"samples": {"meter", "layout", "ts_ms", "latency_ms", "data"},
            "layouts": {"layout", "plan", "idx", "name"},
            "agg_1min": {"meter", "name", "ts", "avg", "min", "max", "n"},
            "agg_10min": {"meter", "name", "ts", "avg", "min", "max", "n"},
            "status": {"ts", "meter", "event", "detail"}}

# ---------------------------------------------------------------------------------------------
# Old harmonic names -> v1.0.3 names. Same regex and rule as janitza_map.canonical (v1.0.3);
# test_ingest_synthetic.py checks both give the same result when the collector code is present.
# ---------------------------------------------------------------------------------------------
OLD_HARMONIC = re.compile(r"^h_([ui])_(l1|l2|l3|n)_(\d+)(_avg|_min|_max|_n)?$")


def canonical(name: str) -> str:
    m = OLD_HARMONIC.match(name)
    if not m:
        return name
    kind, ph, k, suffix = m.group(1), m.group(2), int(m.group(3)), m.group(4) or ""
    if kind == "u":
        return "u_%sn_h%02d_v%s" % (ph, k + 1, suffix)
    return "i_%s_h%02d_a%s" % (ph, 2 * k + 1, suffix)


# ---------------------------------------------------------------------------------------------
DDL = """
CREATE TABLE IF NOT EXISTS readings (meter_id VARCHAR, plan VARCHAR, ts_utc TIMESTAMP,
                                     latency_ms FLOAT, file_day DATE);
CREATE TABLE IF NOT EXISTS raw (meter_id VARCHAR, plan VARCHAR, ts_utc TIMESTAMP,
                                signal VARCHAR, value FLOAT, file_day DATE);
CREATE TABLE IF NOT EXISTS agg (meter_id VARCHAR, rate VARCHAR, ts_utc TIMESTAMP, signal VARCHAR,
                                avg DOUBLE, min DOUBLE, max DOUBLE, n BIGINT, file_day DATE);
CREATE TABLE IF NOT EXISTS status (meter_id VARCHAR, ts_utc TIMESTAMP, event VARCHAR,
                                   detail VARCHAR, file_day DATE);
CREATE TABLE IF NOT EXISTS signals (layout VARCHAR, plan VARCHAR, idx INTEGER, signal VARCHAR,
    name_in_file VARCHAR, path VARCHAR, address INTEGER, type VARCHAR, unit VARCHAR, file_day DATE);
CREATE TABLE IF NOT EXISTS file_meta (key VARCHAR, value VARCHAR, file_day DATE);
CREATE TABLE IF NOT EXISTS meter_info (meter_id VARCHAR, path VARCHAR, value VARCHAR,
                                       ts_utc TIMESTAMP, file_day DATE);
CREATE TABLE IF NOT EXISTS ingest_log (file_day DATE, file_name VARCHAR,   -- no PRIMARY KEY: DuckDB 1.x refuses delete + insert of one key in a transaction
    size_bytes BIGINT, mtime DOUBLE, collector_versions VARCHAR, old_harmonic_names BOOLEAN,
    plans_loaded VARCHAR, readings BIGINT, rows_raw BIGINT, rows_agg BIGINT, rows_status BIGINT,
    ts_min TIMESTAMP, ts_max TIMESTAMP, ingested_at TIMESTAMP, ingest_version VARCHAR);
CREATE OR REPLACE VIEW pq_1s AS
    SELECT meter_id, ts_utc, signal, CAST(value AS DOUBLE) AS value FROM raw
    WHERE plan IN ('fast', 'core');
CREATE OR REPLACE VIEW pq_10min AS
    SELECT meter_id, ts_utc, signal, avg, min, max, n FROM agg WHERE rate = '10min';
CREATE OR REPLACE VIEW pq_1min AS
    SELECT meter_id, ts_utc, signal, avg, min, max, n FROM agg WHERE rate = '1min';
"""
DAY_TABLES = ("readings", "raw", "agg", "status", "signals", "file_meta", "meter_info")


def open_db(path: str) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(path)
    con.execute(DDL)
    return con


def _sqlite_tables(sq) -> dict[str, list[str]]:
    out = {}
    for (t,) in sq.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        out[t] = [r[1] for r in sq.execute(f'PRAGMA table_info("{t}")')]
    return out


def _check_schema(sq):
    tables = _sqlite_tables(sq)
    problems = [f"{t}: missing {sorted(cols - set(tables.get(t, [])))}"
                for t, cols in REQUIRED.items() if not cols <= set(tables.get(t, []))]
    if problems:
        raise ValueError(f"not a common collector day file ({'; '.join(problems)})")


def _insert(con, table, df, day, cols):
    con.register("_chunk", df)
    con.execute(f"INSERT INTO {table} SELECT {cols}, ?::DATE FROM _chunk", [day])
    con.unregister("_chunk")


# ---------------------------------------------------------------------------------------------
def load_file(con, path: Path, day: date, plans: list[str] | None) -> dict:
    """Load one day file inside the caller's transaction. Replaces all rows of that day."""
    st = path.stat()
    tmpdir = tempfile.mkdtemp(prefix="its_ingest_")
    try:
        tmp = Path(tmpdir) / path.name
        shutil.copy2(path, tmp)
        for ext in ("-wal", "-shm"):          # normally absent in the uploaded copy
            side = path.with_name(path.name + ext)
            if side.exists():
                shutil.copy2(side, Path(tmpdir) / side.name)
        sq = sqlite3.connect(f"file:{tmp.as_posix()}?mode=ro", uri=True)
        try:
            _check_schema(sq)
            info = _load_open_file(con, sq, day, plans)
        finally:
            sq.close()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    info.update(file_day=day, file_name=path.name, size_bytes=st.st_size, mtime=st.st_mtime)
    con.execute("DELETE FROM ingest_log WHERE file_day = ?", [day])
    cols = list(info)
    con.execute(f"INSERT INTO ingest_log ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                [info[c] for c in cols])
    return info


def _load_open_file(con, sq, day, plans):
    for t in DAY_TABLES:
        con.execute(f"DELETE FROM {t} WHERE file_day = ?", [day])
    old_names = False

    # layouts: which name sits at which position of each packed reading
    lay = pd.read_sql_query("SELECT * FROM layouts ORDER BY layout, idx", sq)
    for c in ("path", "address", "type", "unit"):
        if c not in lay:
            lay[c] = None
    lay["signal"] = lay["name"].map(canonical)
    old_names |= bool((lay["signal"] != lay["name"]).any())
    _insert(con, "signals", lay, day, "layout, plan, idx, signal, name, path, address, type, unit")

    # readings: one row per meter, plan and time, values packed as little-endian float32
    n_read = n_raw = 0
    ts_min = ts_max = None
    for layout, g in lay.groupby("layout", sort=True):
        plan = str(g["plan"].iloc[0])
        if plans and plan not in plans:
            continue
        names = g.sort_values("idx")["signal"].tolist()
        k = len(names)
        cat = pd.CategoricalDtype(sorted(set(names)))
        codes = pd.Categorical(names, dtype=cat).codes
        cur = sq.execute("SELECT meter, ts_ms, latency_ms, data FROM samples WHERE layout = ? "
                         "ORDER BY meter, ts_ms", (layout,))
        while True:
            rows = cur.fetchmany(CHUNK_ROWS)
            if not rows:
                break
            meters = np.array([r[0] for r in rows], dtype=object)
            ts = pd.to_datetime(np.array([r[1] for r in rows], dtype="int64"), unit="ms")
            lat = np.array([np.nan if r[2] is None else r[2] for r in rows], dtype="float32")
            blobs = [r[3] for r in rows]
            if any(len(b) != 4 * k for b in blobs):   # should not happen: pad with NaN / cut
                blobs = [(b + b"\x00\x00\xc0\x7f" * k)[:4 * k] for b in blobs]
            vals = np.frombuffer(b"".join(blobs), dtype="<f4").reshape(len(rows), k)

            _insert(con, "readings", pd.DataFrame({"meter_id": meters, "plan": plan, "ts_utc": ts,
                                                   "latency_ms": lat}),
                    day, "meter_id, plan, ts_utc, latency_ms")
            n_read += len(rows)
            lo, hi = ts.min(), ts.max()
            ts_min = lo if ts_min is None else min(ts_min, lo)
            ts_max = hi if ts_max is None else max(ts_max, hi)

            flat = vals.reshape(-1)
            ok = np.isfinite(flat)
            df = pd.DataFrame({
                "meter_id": pd.Categorical(np.repeat(meters, k)[ok]),
                "plan": plan,
                "ts_utc": np.repeat(ts.values, k)[ok],
                "signal": pd.Categorical.from_codes(np.tile(codes, len(rows))[ok], dtype=cat),
                "value": flat[ok],
            })
            _insert(con, "raw", df, day, "CAST(meter_id AS VARCHAR), plan, ts_utc, "
                                         "CAST(signal AS VARCHAR), value")
            n_raw += len(df)

    # 1 min and 10 min aggregates (store.py: ts = interval start, epoch seconds)
    n_agg = 0
    for table, rate in (("agg_1min", "1min"), ("agg_10min", "10min")):
        cur = sq.execute(f"SELECT meter, name, ts, avg, min, max, n FROM {table}")
        while True:
            rows = cur.fetchmany(500_000)
            if not rows:
                break
            df = pd.DataFrame.from_records(rows, columns=["meter", "name", "ts", "avg", "min", "max", "n"])
            mapping = {u: canonical(u) for u in df["name"].unique()}
            old_names |= any(a != b for a, b in mapping.items())
            df["signal"] = df["name"].map(mapping)
            df["ts_utc"] = pd.to_datetime(df["ts"].astype("float64"), unit="s")
            _insert(con, "agg", df, day, f"meter, '{rate}', ts_utc, signal, avg, min, max, "
                                         "CAST(n AS BIGINT)")
            n_agg += len(df)

    # status history, meta, meter names
    stt = pd.read_sql_query("SELECT ts, meter, event, detail FROM status", sq)
    stt["ts_utc"] = pd.to_datetime(stt["ts"].astype("float64"), unit="s")
    _insert(con, "status", stt, day, "meter, ts_utc, event, detail")
    versions = []
    for d in stt.loc[stt["event"] == "start"].sort_values("ts")["detail"].astype(str):
        m = re.search(r"version (\d+\.\d+\.\d+)", d)
        if m and m.group(1) not in versions:
            versions.append(m.group(1))
    tables = _sqlite_tables(sq)
    if "meta" in tables:
        meta = pd.read_sql_query("SELECT key, value FROM meta", sq)
        _insert(con, "file_meta", meta, day, "key, value")
        v = meta.loc[meta["key"] == "version", "value"]
        if not versions and len(v):
            versions.append(str(v.iloc[0]))
    if "info" in tables:
        inf = pd.read_sql_query("SELECT meter, path, value, ts FROM info", sq)
        inf["ts_utc"] = pd.to_datetime(inf["ts"].astype("float64"), unit="s")
        _insert(con, "meter_info", inf, day, "meter, path, value, ts_utc")

    return dict(collector_versions=",".join(versions) or None, old_harmonic_names=bool(old_names),
                plans_loaded=",".join(plans) if plans else "all", readings=n_read, rows_raw=n_raw,
                rows_agg=n_agg, rows_status=len(stt),
                ts_min=None if ts_min is None else ts_min.to_pydatetime(),
                ts_max=None if ts_max is None else ts_max.to_pydatetime(),
                ingested_at=datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0),
                ingest_version=VERSION)


# ---------------------------------------------------------------------------------------------
def find_day_files(src: Path) -> list[tuple[date, Path]]:
    out = []
    for p in sorted(src.iterdir()):
        m = FILE_RE.match(p.name)
        if m and p.is_file():
            out.append((date.fromisoformat(m.group(1)), p))
    return out


def ingest(src: str, db: str, plans: list[str] | None = None, force=False, verbose=True) -> list[dict]:
    """Load new or changed day files. Returns one dict per loaded file."""
    src_p = Path(src)
    if not src_p.is_dir():
        raise SystemExit(f"Folder not found: {src}")
    con = open_db(db)
    done = {r[0]: r[1:] for r in con.execute(
        "SELECT file_day, size_bytes, mtime, plans_loaded FROM ingest_log").fetchall()}
    want = ",".join(plans) if plans else "all"
    loaded = []
    files = find_day_files(src_p)
    if verbose:
        print(f"ingest.py {VERSION}: {len(files)} day file(s) in {src}")
    for day, path in files:
        st = path.stat()
        prev = done.get(day)
        if (not force and prev and prev[0] == st.st_size and abs(prev[1] - st.st_mtime) < 1e-3
                and prev[2] == want):
            continue
        t0 = time.time()
        con.execute("BEGIN TRANSACTION")
        try:
            info = load_file(con, path, day, plans)
            con.execute("COMMIT")
        except Exception as e:  # broken / half-synced file: report, skip, keep going
            con.execute("ROLLBACK")
            print(f"  {path.name}: NOT loaded ({type(e).__name__}: {e})", file=sys.stderr)
            continue
        loaded.append(info)
        if verbose:
            what = "reloaded (file changed)" if prev else "loaded"
            print(f"  {path.name}: {what} in {time.time() - t0:.1f} s - {info['readings']:,} readings, "
                  f"{info['rows_raw']:,} values, {info['rows_agg']:,} averages, "
                  f"{info['rows_status']:,} status lines, collector {info['collector_versions'] or '?'}"
                  + (", old harmonic names renamed" if info["old_harmonic_names"] else ""))
    if verbose and not loaded:
        print("  nothing new")
    con.close()
    return loaded


def inspect(path: str):
    sq = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    for t, cols in _sqlite_tables(sq).items():
        n = sq.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
        print(f"[{t}] {n:,} rows; columns: {', '.join(cols)}")
    print("\nplans / layouts:")
    for r in sq.execute("SELECT plan, layout, count(*) FROM layouts GROUP BY 1, 2 ORDER BY 1"):
        print("  ", r)
    print("\nmeta:")
    for r in sq.execute("SELECT key, value FROM meta ORDER BY key"):
        print("  ", r)
    sq.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Load collector day files into DuckDB (read-only on the sources).")
    ap.add_argument("--src", help="sciebo-synced folder with common_YYYY-MM-DD.db")
    ap.add_argument("--db", default="its.duckdb", help="DuckDB file (default its.duckdb)")
    ap.add_argument("--plans", help="raw plans to load, e.g. fast,slow (default: all)")
    ap.add_argument("--force", action="store_true", help="reload every file")
    ap.add_argument("--inspect", metavar="DAYFILE", help="show what is in one day file and stop")
    a = ap.parse_args(argv)
    if a.inspect:
        inspect(a.inspect)
        return
    if not a.src:
        ap.error("--src is required")
    plans = [p.strip() for p in a.plans.split(",")] if a.plans else None
    ingest(a.src, a.db, plans, a.force)


if __name__ == "__main__":
    main()
