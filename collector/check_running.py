"""Is the common collector running on this PC, and what did it log last? Read-only, changes nothing.

  py check_running.py
"""
import datetime as dt
import glob
import os
import socket
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from campus_collector import LOCK_PORT  # noqa: E402


def running():
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", LOCK_PORT))
        return False                      # we could take the port: no collector holds it
    except OSError:
        return True
    finally:
        s.close()


def main():
    print("Collector running now:", "YES" if running() else "NO")
    files = sorted(glob.glob(os.path.join(HERE, "data", "common_*.db")))
    if not files:
        print("No day file in data/")
        return
    f = files[-1]
    c = sqlite3.connect("file:%s?mode=ro" % f.replace("\\", "/"), uri=True, timeout=10)
    print("Newest day file:", os.path.basename(f))
    newest = c.execute("SELECT max(ts_ms) FROM samples").fetchone()[0]
    if newest:
        age = dt.datetime.now().timestamp() - newest / 1000
        print("Newest reading: %s (%.0f s ago)" % (dt.datetime.fromtimestamp(newest / 1000).strftime("%Y-%m-%d %H:%M:%S"), age))
    print("Last status lines:")
    for ts, meter, event, detail in c.execute("SELECT * FROM (SELECT * FROM status ORDER BY ts DESC LIMIT 8) ORDER BY ts"):
        print("  %s  %-6s %-14s %s" % (dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"), meter, event, detail))
    c.close()


if __name__ == "__main__":
    main()
