"""Alarm without a laptop: "I am alive" signals to Healthchecks.io (since v1.5.2).

Healthchecks.io waits for a signal every minute. If the signals stop for longer than the grace time
(we set 10 min there), it sends an alarm to our Telegram group. It runs on their servers, so it also
warns when the lab PC is off, crashed, restarted or logged out, or the network is down.

Two checks, both optional. The addresses go in sciebo.ini (only on the lab PC, never in git):

  [healthcheck]
  alive_url  = https://hc-ping.com/<uuid-1>   signal after campus_live.db AND campus_live_1min.csv were
                                               uploaded to sciebo (so it also catches failing uploads)
  meters_url = https://hc-ping.com/<uuid-2>   signal only when every enabled meter delivered in the last 30 s;
                                               otherwise a log line (<url>/log) naming the offline meters

What is sent: the bare signal plus one short text line ("5/5 meters online"). No measurement data,
no IP addresses, no passwords. A failed signal is logged once and never stops the collector.

Test from the lab PC, without restarting the collector (sends one signal to each address):

  py heartbeat.py --test
"""
import argparse
import configparser
import os
import sqlite3
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def load(path):
    """[healthcheck] from sciebo.ini -> {"alive_url": ..., "meters_url": ...} or None."""
    if not path or not os.path.exists(path):
        return None
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(path, encoding="utf-8")
    if not cp.has_section("healthcheck"):
        return None
    s = cp["healthcheck"]
    cfg = {k: s.get(k, "").strip().rstrip("/") for k in ("alive_url", "meters_url")}
    for k, v in cfg.items():
        if v and not v.startswith("https://") and "127.0.0.1" not in v:   # 127.0.0.1 only for the tests
            raise ValueError("[healthcheck] %s must start with https://" % k)
    if not (cfg["alive_url"] or cfg["meters_url"]):
        return None
    return cfg


def send(url, text="", timeout=10, opener=urllib.request.urlopen):
    """One signal (POST with a short text). Returns the HTTP status; raises on network errors."""
    req = urllib.request.Request(url, data=text.encode("utf-8")[:1000], method="POST",
                                 headers={"User-Agent": "its-common-collector", "Content-Type": "text/plain"})
    with opener(req, timeout=timeout) as r:
        return r.status


def meters_online(live_db, expected):
    """From meters_now in campus_live.db: (online ids, offline ids) of the expected meters."""
    con = sqlite3.connect("file:%s?mode=ro" % os.path.abspath(live_db).replace("\\", "/"), uri=True, timeout=10)
    try:
        rows = dict(con.execute("SELECT meter, online FROM meters_now").fetchall())
    finally:
        con.close()
    online = [m for m in expected if rows.get(m) == 1]
    return online, [m for m in expected if m not in online]


class Heartbeat:
    """Called by the live writer after every successful upload round."""

    def __init__(self, cfg, expected, status, opener=urllib.request.urlopen):
        self.cfg, self.expected, self.status, self.opener = cfg, list(expected), status, opener
        self.failing = {}                                   # url key -> True while signals fail (log once)
        self.last_meters_ok = None

    def _send(self, key, url, text):
        try:
            send(url, text, opener=self.opener)
            if self.failing.get(key):
                self.status("ping", "ping_ok", "%s signal works again" % key)
            self.failing[key] = False
        except Exception as exc:                            # never stop anything because of the alarm service
            if not self.failing.get(key):
                self.status("ping", "ping_failed", "%s: %s: %s" % (key, type(exc).__name__, exc))
            self.failing[key] = True

    def after_upload(self, live_db):
        """campus_live.db + csv are on sciebo: send the alive signal, then the meters signal."""
        if self.cfg.get("alive_url"):
            self._send("alive", self.cfg["alive_url"], "live files uploaded")
        if self.cfg.get("meters_url") and self.expected:
            try:
                online, offline = meters_online(live_db, self.expected)
            except Exception as exc:
                online, offline = [], list(self.expected)
                self.status("ping", "meters_unknown", "%s: %s" % (type(exc).__name__, exc))
            text = "%d/%d meters online" % (len(online), len(self.expected))
            if offline:
                # /log keeps the check's state: the alarm comes only if this lasts longer than the grace time
                self._send("meters", self.cfg["meters_url"] + "/log", text + "; offline: " + ", ".join(offline))
            else:
                self._send("meters", self.cfg["meters_url"], text)
            ok = not offline
            if ok != self.last_meters_ok:
                self.status("ping", "meters_all_on" if ok else "meters_missing", text)
                self.last_meters_ok = ok


def main(argv=None):
    ap = argparse.ArgumentParser(description="send one test signal to each Healthchecks.io address in sciebo.ini")
    ap.add_argument("--sciebo", default=os.path.join(HERE, "sciebo.ini"))
    ap.add_argument("--test", action="store_true", help="send one test signal to each address")
    a = ap.parse_args(argv)
    cfg = load(a.sciebo)
    if not cfg:
        print("No [healthcheck] section with alive_url / meters_url in %s." % a.sciebo)
        return 2
    if not a.test:
        ap.print_help()
        return 0
    bad = 0
    for key in ("alive_url", "meters_url"):
        url = cfg.get(key)
        if not url:
            print("%-10s not set" % key)
            continue
        try:
            code = send(url, "test from the lab PC (heartbeat.py --test)")
            print("%-10s OK (HTTP %s): Healthchecks.io received it. Check the web page: 'Last ping' = now." % (key, code))
        except Exception as exc:
            bad += 1
            print("%-10s FAILED: %s: %s" % (key, type(exc).__name__, exc))
    if bad:
        print("\nThe lab PC cannot reach hc-ping.com. Tell me the error line; do not restart the collector yet.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
