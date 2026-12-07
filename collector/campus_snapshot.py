"""Snapshot part of the common collector: the small files for dashboards (live) and trends (history).

campus_collector.py reads the meters and writes the day files (common_YYYY-MM-DD.db, uploaded every hour;
plus campus_day_YYYY-MM-DD.zip as CSV). campus_snapshot.py turns the day files into small files:

  file                  every        for            content
  campus_live.db        60 s         live data      every 1-s reading of the last 15 min, latest, freshness
  campus_live_1min.csv  60 s         live data      1-min averages of the last 60 min (Excel)
  campus_history.db.gz  60 min       trends         10-min values + harmonic spectra, last 7 days

Normally the collector runs this part itself (nothing to start). It can also run as its own program,
e.g. to restart it while the collector keeps recording untouched:

  py campus_collector.py --no-snapshots        the collector without the snapshot part
  py campus_snapshot.py                        the snapshot part alone (Ctrl+C to stop)
  py campus_snapshot.py --once                 make and upload every snapshot file now, then stop (a test)

It only reads the day files (read-only) and writes the snapshot files; it never talks to the meters.
"""
import argparse
import configparser
import datetime as dt
import os
import socket
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import heartbeat  # noqa: E402
import livefile  # noqa: E402
import sciebo_upload  # noqa: E402

LOCK_PORT = 47812                                    # one campus_snapshot.py at a time (the collector uses 47811)


def start(folder, scfg, meters, status, stop, upload=True, live_every=None, live_min=None):
    """Start the snapshot threads. Used by campus_collector.py and by campus_snapshot.py. Returns the threads."""
    live_every = live_every if live_every is not None else (scfg["live_every_s"] if scfg else 60.0)
    live_min = live_min if live_min is not None else (scfg["live_minutes"] if scfg else 15)
    dav = None
    if scfg and scfg["enabled"] and upload:
        dav = sciebo_upload.WebDav(scfg["url"], scfg["user"], scfg["password"])
    hb = None
    if dav is not None and scfg.get("healthcheck"):
        hb = heartbeat.Heartbeat(scfg["healthcheck"], [m["id"] for m in meters], status)
        status("ping", "ping_on", "Healthchecks.io signal after each live upload:%s%s"
               % (" alive" if scfg["healthcheck"].get("alive_url") else "",
                  " meters" if scfg["healthcheck"].get("meters_url") else ""))
    threads = []
    if live_every > 0:
        csv_min = scfg["live_csv_minutes"] if scfg else 60
        threads.append(livefile.LiveWriter(folder, status, stop, every_s=live_every, minutes=live_min, dav=dav,
                                           csv_minutes=csv_min, heartbeat=hb))
        status("live", "live_on", "campus_live.db (last %d min)%s every %.0f s%s"
               % (live_min, " + campus_live_1min.csv (last %d min)" % csv_min if csv_min else "", live_every,
                  ", uploaded" if dav else ""))
    hist_every = scfg["history_every_min"] if scfg else 60.0
    hist_days = scfg["history_days"] if scfg else 7
    if hist_every > 0:
        threads.append(livefile.HistoryWriter(folder, status, stop, every_s=hist_every * 60, days=hist_days, dav=dav))
        status("live", "history_on", "campus_history.db.gz (last %d days, 10 min) every %.0f min%s"
               % (hist_days, hist_every, ", uploaded" if dav else ""))
    for t in threads:
        t.start()
    return threads


def _settings(a):
    import campus_collector as col
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(col.here(a.config), encoding="utf-8")
    folder = col.here(a.data or cfg["collector"].get("data_folder", "data"))
    meters = col.load_meters(col.here(a.meters), None)
    scfg = None
    if os.path.exists(col.here(a.sciebo)):
        scfg = sciebo_upload.load_config(col.here(a.sciebo))
    return folder, meters, scfg


def main(argv=None):
    ap = argparse.ArgumentParser(description="live and history files from the day files")
    ap.add_argument("--config", default="collector.ini")
    ap.add_argument("--meters", default="meters.csv")
    ap.add_argument("--sciebo", default="sciebo.ini")
    ap.add_argument("--data", help="folder of the day files (default from collector.ini)")
    ap.add_argument("--no-upload", action="store_true")
    ap.add_argument("--once", action="store_true", help="make (and upload) every snapshot file now, then stop")
    a = ap.parse_args(argv)
    folder, meters, scfg = _settings(a)
    if not os.path.isdir(folder):
        print("STOP: no data folder %s" % folder)
        return 2
    log_path = os.path.join(folder, "snapshot.log")

    def status(where, event, detail=""):
        line = "%s  %-7s %-16s %s" % (dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), where, event, detail)
        print(line, flush=True)
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    if a.once:
        stop = threading.Event()
        threads = start(folder, scfg, meters, status, stop, upload=not a.no_upload)
        stop.set()                                    # threads stay idle: run each one once, here
        for t in threads:
            t0 = time.time()
            t.run_once()
            status("once", "made", "%s in %.1f s" % (t.name, time.time() - t0))
        return 0

    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        print("campus_snapshot.py is already running on this PC.")
        return 3
    stop = threading.Event()
    start(folder, scfg, meters, status, stop, upload=not a.no_upload)
    status("snap", "start", "campus_snapshot.py: reading day files in %s (Ctrl+C to stop)" % folder)
    try:
        while not stop.wait(1):
            pass
    except KeyboardInterrupt:
        stop.set()
        status("snap", "stop", "Ctrl+C")
    return 0


if __name__ == "__main__":
    sys.exit(main())
