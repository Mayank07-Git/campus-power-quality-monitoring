"""Live mode: keep DuckDB up to date from sciebo and serve the dashboard, in one command.

  python dashboard/live.py --src "<synced sciebo folder>" --db ~/ITS_analysis_package/its.duckdb \
                           --analysis ~/ITS_analysis_package

Every --every seconds (default 300):
  1. optional: download new day files with the analysis package's sciebo_sync.py (--sync-ini)
     (not needed when the sciebo desktop client syncs the folder)
  2. load new or changed day files into DuckDB (analysis/ingest/ingest.py; unchanged files are skipped)
  3. if something was loaded: clear the dashboard's cache, so the next refresh shows the new data
The dashboard itself runs in the same process and refreshes the open page every minute.
While a load runs, the dashboard keeps showing the last result.

Live view (collector v1.1.0+): the collector uploads campus_live.db (last 15 min) every minute into the same
sciebo folder; the dashboard reads it directly, so "now" values, today's curve and the 1-s charts are
about 1-2 minutes behind the meters. History (everything older) comes from DuckDB, updated from the
hourly day files. Without campus_live.db the dashboard falls back to the hourly data. Stop with Ctrl+C.
Read-only towards sciebo and the meters; writes only the DuckDB file and live.log.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from app import build_app  # noqa: E402
from data import DataSource  # noqa: E402


def mirror_day_files(src: str, dst: str, settle_s: float = 15.0) -> list[str]:
    """Copy new or changed common_*.db files from the synced sciebo folder to a local folder.

    Nothing ever opens a database inside the synced folder: SQLite would create name.db-wal / name.db-shm
    next to it, and the sciebo desktop client would upload them into the shared folder (seen on 7 Dec 2026).
    A plain file copy creates nothing there. Files changed in the last `settle_s` seconds are left for the
    next round (the client may still be writing them). Returns the names copied."""
    os.makedirs(dst, exist_ok=True)
    copied = []
    now = time.time()
    for name in sorted(os.listdir(src)):
        if not (name.startswith("common_") and name.endswith(".db")):
            continue
        s = os.path.join(src, name)
        d = os.path.join(dst, name)
        st = os.stat(s)
        if now - st.st_mtime < settle_s:
            continue
        if os.path.exists(d):
            dt_ = os.stat(d)
            if dt_.st_size == st.st_size and int(dt_.st_mtime) == int(st.st_mtime):
                continue
        tmp = d + ".part"
        shutil.copyfile(s, tmp)
        os.utime(tmp, (st.st_atime, st.st_mtime))       # keep sciebo's time, so unchanged files stay skipped
        os.replace(tmp, d)
        copied.append(name)
    return copied


class Updater(threading.Thread):
    def __init__(self, ds: DataSource, src: str, db: str, analysis: Path, every: int, sync_ini: str | None, log: Path,
                 plans: str = "", mirror: str | None = None):
        threading.Thread.__init__(self, name="updater", daemon=True)
        self.ds, self.src, self.db, self.analysis = ds, src, db, analysis
        self.mirror = mirror                            # local copy of the day files; ingest reads only this
        self.every, self.sync_ini, self.log_path = every, sync_ini, log
        self.plans = plans
        self.stop = threading.Event()
        self.last_ok = None

    def log(self, msg: str):
        line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
        print(line, flush=True)
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def run_step(self, args: list[str], name: str, timeout: int) -> tuple[bool, str]:
        try:
            r = subprocess.run([sys.executable] + args, capture_output=True, text=True, timeout=timeout,
                               cwd=str(self.analysis))
        except subprocess.TimeoutExpired:
            return False, f"{name}: timed out after {timeout} s"
        out = (r.stdout + r.stderr).strip()
        return r.returncode == 0, out

    def once(self):
        if self.sync_ini:
            ok, out = self.run_step(["ingest/sciebo_sync.py", "--ini", self.sync_ini, "--dest", self.src], "sync", 1800)
            self.log("sync " + ("ok" if ok else "FAILED") + (": " + out.splitlines()[-1] if out else ""))
        source = self.src
        if self.mirror:
            try:
                copied = mirror_day_files(self.src, self.mirror)
                if copied:
                    self.log("copied to local mirror: " + ", ".join(copied))
            except OSError as exc:
                self.log(f"mirror FAILED ({type(exc).__name__}: {exc}); retry next round")
                return
            source = self.mirror
        args = ["ingest/ingest.py", "--src", source, "--db", self.db]
        if self.plans:
            args += ["--plans", self.plans]
        ok, out = self.run_step(args, "ingest", 1800)
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        loaded = [ln for ln in lines if ".db:" in ln and ("loaded" in ln or "reloaded" in ln) and "NOT loaded" not in ln]
        problems = [ln for ln in lines if "NOT loaded" in ln]
        if not ok:
            self.log("ingest FAILED: " + (lines[-1] if lines else "no output"))
            return
        if loaded:
            self.ds.clear()
            for ln in loaded:
                self.log("loaded " + ln.split(" - ")[0])
        for ln in problems:
            self.log("skipped (retry next round): " + ln)
        self.last_ok = dt.datetime.now()

    def run(self):
        self.log(f"live mode: checking {self.src} every {self.every} s")
        while not self.stop.is_set():
            try:
                self.once()
            except Exception as exc:                   # never stop the loop
                self.log(f"update error: {type(exc).__name__}: {exc}")
            self.stop.wait(self.every)


def main(argv=None):
    ap = argparse.ArgumentParser(description="sciebo -> DuckDB -> dashboard, automatically")
    ap.add_argument("--src", required=True, help="folder with the common_YYYY-MM-DD.db files (sciebo client folder)")
    ap.add_argument("--db", required=True, help="DuckDB file, e.g. ~/ITS_analysis_package/its.duckdb")
    ap.add_argument("--analysis", required=True, help="folder of the analysis package")
    ap.add_argument("--every", type=int, default=300, help="seconds between checks (default 300)")
    ap.add_argument("--sync-ini", help="optional: sciebo_sync.ini for direct WebDAV download instead of the sciebo client")
    ap.add_argument("--live", help="campus_live.db from collector v1.1.0+ (default: <src>/campus_live.db)")
    ap.add_argument("--plans", default="core,fast,slow,harmonics,extra",
                    help="raw plans loaded into DuckDB (default skips iharm: 52 values/s would make DuckDB huge; "
                         "its 10-min averages are always loaded). Use 'all' for everything.")
    ap.add_argument("--mirror", default="~/its_mirror",
                    help="local folder for copies of the day files; ingest reads only these, never the synced sciebo "
                         "folder (prevents .db-wal/.db-shm files in sciebo). 'off' = read the sciebo folder directly")
    ap.add_argument("--host", default="127.0.0.1", help="127.0.0.1 = only this laptop; 0.0.0.0 = others in the same network")
    ap.add_argument("--port", type=int, default=8050)
    ap.add_argument("--users", help="users file (dashboard/users.py): everyone must sign in; needed for --host 0.0.0.0")
    ap.add_argument("--plans-dir", help="folder with the floor plan pictures (default ~/its_plans)")
    ap.add_argument("--secure-cookie", action="store_true", help="only when the dashboard is reached over HTTPS")
    a = ap.parse_args(argv)

    analysis = Path(a.analysis).expanduser().resolve()
    db = str(Path(a.db).expanduser().resolve())
    src = str(Path(a.src).expanduser().resolve())
    if not (analysis / "ingest" / "ingest.py").exists():
        sys.exit(f"ingest/ingest.py not found under {analysis}")
    if not Path(src).is_dir():
        sys.exit(f"Folder not found: {src}")

    from app import open_users
    users = open_users(a.users, a.host)              # stops early if other devices could reach it without a login
    live_path = a.live or str(Path(src) / "campus_live.db")
    ds = DataSource(db, str(analysis), live_path)
    mirror = None if a.mirror == "off" else str(Path(a.mirror).expanduser().resolve())
    up = Updater(ds, src, db, analysis, a.every, a.sync_ini, HERE / "live.log", "" if a.plans == "all" else a.plans,
                 mirror=mirror)
    up.once()                                          # first load before the dashboard starts
    up.start()
    app = build_app(ds, users=users, files_dir=src, secure_cookie=a.secure_cookie, plans_dir=a.plans_dir)
    print(f"Dashboard: http://{a.host if a.host != '0.0.0.0' else '127.0.0.1'}:{a.port}  (Ctrl+C to stop)")
    try:
        app.run(host=a.host, port=a.port, debug=False)
    finally:
        up.stop.set()


if __name__ == "__main__":
    main()
