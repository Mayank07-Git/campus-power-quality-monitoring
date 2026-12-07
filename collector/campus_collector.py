"""Common collector for the three ITS case-study teams: reads the five released Janitza UMG 800 meters
(read-only, Modbus function code 3) and writes one database per day that all teams share.

  python campus_collector.py --plans        show what will be read (no connection to any meter)
  python campus_collector.py --test 120     record for 2 minutes, then print a summary
  python campus_collector.py                record until the window is closed (start_collector.bat restarts it)

What is read (settings in collector.ini):
  fast       every 1 s: core addresses 1000-1124 (always; need no Janitza list)
             + other Janitza values (only with maps/janitza-default_mappings.csv)
  slow       power-quality values every 10 s (only with the list)
  harmonics  spectra every 60 s              (only with the list)
  live file  data/live/campus_live.db = last 15 min, written and uploaded every 60 s (since v1.1.0)
  info       meter and group name, once after each connect

Only the five released addresses in meters.csv are accepted. Plain Python 3.8+, no packages.
"""
import argparse
import re
import configparser
import csv
import datetime as dt
import os
import socket
import sys
import threading
import time

import janitza_map as jm
import livefile
import modbus_ro
import sciebo_upload
from store import DayStore, Plan

__version__ = "1.5.2"
HERE = os.path.dirname(os.path.abspath(__file__))
NAN = float("nan")
LOCK_PORT = 47811                    # a second copy on the same PC cannot bind it and stops


def here(path):
    return path if os.path.isabs(path) else os.path.join(HERE, path)


def keep_awake(on=True):
    """Ask Windows not to sleep while the collector runs. Does nothing on other systems."""
    try:
        import ctypes
        flags = 0x80000000 | (0x00000001 if on else 0)
        return bool(ctypes.windll.kernel32.SetThreadExecutionState(flags))
    except (AttributeError, OSError):
        return False


def load_meters(path, only=None):
    with open(path, encoding="utf-8", newline="") as f:
        lines = [ln for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
    meters = []
    for r in csv.DictReader(lines):
        if r["enabled"].strip() not in ("1", "yes", "true"):
            continue
        if only and r["id"].strip() not in only:
            continue
        host = r["host"].strip()
        if host not in modbus_ro.RELEASED | modbus_ro.LOCAL:
            raise ValueError("%s: %s is not one of the five released meters. Not allowed." % (r["id"], host))
        meters.append({"id": r["id"].strip(), "janitza_name": r["janitza_name"].strip(), "host": host,
                       "port": int(r["port"]), "unit_id": int(r["unit_id"])})
    return meters


def lines_of(cfg, section):
    raw = cfg.get(section, "patterns", fallback="")
    return [ln.strip() for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#")]


def load_equivalents(path):
    """check_map.py result: browse path -> core address (the same value, so it is read only once)."""
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8", newline="") as f:
        lines = [ln for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
    return {r["path"]: int(r["core_address"]) for r in csv.DictReader(lines) if r.get("core_address", "").strip()}


def build_plans(cfg, merge_fast=True):
    """-> (plans, info_entries, notes). Works with and without the Janitza list.
    merge_fast: core and fast values go into one 1-second plan "fast" (one row per second per meter)."""
    c = cfg["collector"]
    group = c.get("group", "1")
    notes = []
    core = jm.load_core(here(cfg.get("core", "file")))
    equiv = load_equivalents(here(c.get("equivalents_file", "maps/core_equivalents.csv")))
    by_addr = {e["addr"]: e for e in core}
    for path, addr in equiv.items():
        if addr in by_addr and by_addr[addr]["path"].startswith("core/"):
            by_addr[addr]["path"] = path                    # document the confirmed Janitza name
    plans = [Plan("core", cfg.getfloat("core", "interval_s", fallback=1), core, raw_can_pause=True)]
    map_path = here(c.get("map_file", "maps/janitza-default_mappings.csv"))
    info = []
    if not os.path.exists(map_path):
        notes.append("No Janitza list (%s): recording the core values only." % os.path.relpath(map_path, HERE))
        if merge_fast:
            plans = [Plan("fast", plans[0].interval_s, core, raw_can_pause=True)]
        return plans, info, notes
    entries = jm.load_map(map_path)
    notes.append("Janitza list: %d values in %s" % (len(entries), os.path.basename(map_path)))
    # The Janitza list itself contains addresses 1000-1124: give the core values their official
    # names (browse paths) and never read the same address twice.
    at = {e["addr"]: e for e in entries}
    for e in core:
        if e["path"].startswith("core/") and e["addr"] in at:
            e["path"] = at[e["addr"]]["path"]
    core_addrs = {e["addr"] for e in core}
    used = {e["name"] for e in core}
    # section: default averages, may pause on a full disk, default connection
    sections = (("fast", ("1min", "10min"), True, "main"), ("slow", ("1min", "10min"), False, "main"),
                ("iharm", ("10min",), True, "main"), ("harmonics", ("10min",), False, "second"))
    for section, agg, can_pause, conn in sections:
        if not cfg.has_section(section):
            continue
        conn = cfg.get(section, "connection", fallback=conn).strip()
        if conn not in ("main", "second"):
            raise ValueError("[%s] connection must be main or second, not %s" % (section, conn))
        patterns = [p.replace("{g}", group) for p in lines_of(cfg, section)]
        chosen, skipped = [], 0
        for p in patterns:
            if not jm.select(entries, [p]):
                notes.append("%s: nothing in the list matches %s" % (section, p))
        for e in jm.select(entries, patterns):
            if e["fmt"] == "s":
                continue
            if e["path"] in equiv or e["addr"] in core_addrs:
                skipped += 1                                 # same value as a core address
                continue
            name, unit = jm.short_name(e["path"])
            if name in used:
                name = name + "_map"
            n, k = name, 2
            while n in used:
                n, k = "%s_%d" % (name, k), k + 1
            used.add(n)
            chosen.append(dict(e, name=n, unit=unit))
        if chosen:
            plans.append(Plan(section, cfg.getfloat(section, "interval_s"), chosen, agg=agg, raw_can_pause=can_pause,
                              connection=conn))
        notes.append("%s: %d values%s" % (section, len(chosen), ", %d skipped (same as core)" % skipped if skipped else ""))
    extra = build_extra(cfg, entries, used, core_addrs, notes)
    if extra:
        plans.append(extra)
    info = [e for e in jm.select(entries, [p.replace("{g}", group) for p in lines_of(cfg, "info")]) if e["fmt"] == "s"]
    if merge_fast:
        fast = [p for p in plans if p.name == "fast"]
        extra = fast[0].entries if fast else []
        plans = [Plan("fast", plans[0].interval_s, plans[0].entries + extra, raw_can_pause=True, connection="main")] + \
                [p for p in plans[1:] if p.name != "fast"]
    return plans, info, notes


def build_extra(cfg, entries, used, core_addrs, notes):
    """[extra]: a few chosen values, optionally only on some meters (e.g. the PE current on R3236).
    Each pattern line:  <browse path>            -> short name made from the path, prefixed g<N>_
                        <browse path> -> <name> <unit>   -> your own name and unit (one path only)"""
    if not cfg.has_section("extra"):
        return None
    s = cfg["extra"]
    meters = [m.strip() for m in s.get("meters", "all").split(",") if m.strip()]
    meters = None if not meters or meters == ["all"] else meters
    chosen = []
    for line in lines_of(cfg, "extra"):
        path, _, rename = (x.strip() for x in line.partition("->"))
        found = [e for e in jm.select(entries, [path]) if e["fmt"] != "s"]
        if not found:
            notes.append("extra: nothing in the list matches %s" % path)
            continue
        if rename and len(found) > 1:
            notes.append("extra: %s matches %d values, a name is only allowed for one path" % (path, len(found)))
            continue
        for e in found:
            if rename:
                parts = rename.split()
                name, unit = parts[0], (parts[1] if len(parts) > 1 else "")
            else:
                name, unit = jm.short_name(e["path"])
                m = re.search(r"VirtualMeter/Group(\d+)/", e["path"])
                if m:
                    name = "g%s_%s" % (m.group(1), name)
            if name in used or e["addr"] in core_addrs:
                notes.append("extra: %s (%s) is already recorded, skipped" % (name, e["path"]))
                continue
            used.add(name)
            chosen.append(dict(e, name=name, unit=unit))
    if not chosen:
        return None
    plan = Plan("extra", s.getfloat("interval_s", fallback=1), chosen, agg=("1min", "10min"), meters=meters)
    notes.append("extra: %d values every %.0f s on %s" % (len(chosen), plan.interval_s, ", ".join(meters) if meters else "all meters"))
    return plan


class MeterReader(threading.Thread):
    def __init__(self, meter, plans, info, store, stop, timeout=2.0, tag=""):
        threading.Thread.__init__(self, name=meter["id"] + tag, daemon=True)
        self.m, self.plans, self.info, self.store, self.stop = meter, plans, info, store, stop
        self.tag = tag
        self.client = modbus_ro.ReadOnlyClient(meter["host"], meter["port"], meter["unit_id"], timeout)
        self.bad = set()                                   # addresses the meter refuses (logged once)
        self.blocks = {}
        self.stats = {"ok": 0, "errors": 0, "late": 0, "latency": 0.0}
        self.online = None
        self._rebuild()

    def _rebuild(self):
        for p in self.plans:
            self.blocks[p.name] = jm.make_blocks([e for e in p.entries if e["addr"] not in self.bad])

    def _values(self, entries, blocks):
        got = {}
        for start, count, members in blocks:
            try:
                regs = self.client.read(start, count)
                for e in members:
                    i = e["addr"] - start
                    got[e["addr"]] = jm.decode(regs[i:i + e["regs"]], e["fmt"])
            except modbus_ro.ModbusError:
                refused = []
                for e in members:                          # one value does not exist: read one by one
                    try:
                        got[e["addr"]] = jm.decode(self.client.read(e["addr"], e["regs"]), e["fmt"])
                    except modbus_ro.ModbusError:
                        refused.append(e)
                if refused:
                    self.bad.update(e["addr"] for e in refused)
                    self._rebuild()
                    self.store.status(self.m["id"], "values_refused", "%d value(s), e.g. %s at %d; recorded as empty"
                                      % (len(refused), refused[0]["path"], refused[0]["addr"]))
        return got

    def read_plan(self, plan):
        t0 = time.time()
        got = self._values(plan.entries, self.blocks[plan.name])
        latency = (time.time() - t0) * 1000
        values = [got.get(e["addr"], NAN) for e in plan.entries]
        self.store.put(self.m["id"], plan.name, t0, round(latency, 1), values)
        self.stats["ok"] += 1
        self.stats["latency"] += latency

    def read_info(self):
        if not self.info:
            return
        entries, self.info = self.info, []        # tried once per run only, even if it fails
        texts = {}
        for e in entries:
            try:
                texts[e["path"]] = jm.decode(self.client.read(e["addr"], min(e["regs"], 120)), "s")
            except modbus_ro.ModbusError:
                pass
        self.store.put_info(self.m["id"], time.time(), texts)

    def run(self):
        backoff, down_since = 1.0, None
        due = {p.name: 0.0 for p in self.plans}
        while not self.stop.is_set():
            try:
                if self.client.sock is None:
                    self.client.connect()
                    self.read_info()
                now = time.time()
                for p in self.plans:
                    if now >= due[p.name]:
                        if due[p.name] and now - due[p.name] > p.interval_s:
                            self.stats["late"] += 1
                            missed = int((now - due[p.name]) // p.interval_s)
                            self.store.status(self.m["id"], "missed", "%s: %d x %g s skipped (read ran late)"
                                              % (p.name, missed, p.interval_s))
                        self.read_plan(p)
                        due[p.name] = (int(now // p.interval_s) + 1) * p.interval_s
                if self.online is not True:
                    detail = "%s:%d%s" % (self.m["host"], self.m["port"], " (%s connection)" % self.tag if self.tag else "")
                    if down_since:
                        detail += ", back after %.0f s" % (time.time() - down_since)
                    self.store.status(self.m["id"], "online", detail)
                    self.online, down_since, backoff = True, None, 1.0
                wait = min(due.values()) - time.time()
                if wait > 0:
                    self.stop.wait(wait)
            except (OSError, ConnectionError, ValueError) as exc:
                self.client.close()
                self.stats["errors"] += 1
                if self.online is not False:
                    self.store.status(self.m["id"], "offline", "%s: %s" % (type(exc).__name__, exc))
                    self.online, down_since = False, down_since or time.time()
                self.stop.wait(backoff)
                backoff = min(backoff * 2, 5.0)              # retry after 1, 2, 4, 5, 5 ... s
        self.client.close()


def summary(readers, store):
    out = []
    for r in readers:
        s = r.stats
        lat = s["latency"] / s["ok"] if s["ok"] else 0
        rows = ", ".join("%s %d" % (p.name, store.counts.get((r.m["id"], p.name), 0)) for p in r.plans)
        out.append("  %-6s %-8s rows: %s | errors %d, late %d, avg %.0f ms per read"
                   % (r.m["id"] if not r.tag else "  +",  {True: "online", False: "OFFLINE", None: "waiting"}[r.online], rows, s["errors"], s["late"], lat))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Common collector (read-only) for the five UMG 800 meters")
    ap.add_argument("--config", default="collector.ini")
    ap.add_argument("--meters", default="meters.csv")
    ap.add_argument("--only", help="e.g. R3105,R3214 (default: all five)")
    ap.add_argument("--data", help="folder for the day files (default from collector.ini)")
    ap.add_argument("--plans", action="store_true", help="show what would be read, then stop (no network)")
    ap.add_argument("--test", type=float, metavar="SECONDS", help="record this long, then stop")
    ap.add_argument("--sciebo", default="sciebo.ini")
    ap.add_argument("--no-upload", action="store_true")
    ap.add_argument("--no-snapshots", action="store_true",
                    help="do not make live/history files here (run campus_snapshot.py as its own program instead)")
    ap.add_argument("--live-every", type=float, help="seconds between campus_live.db files (default: sciebo.ini or 60; 0 = off)")
    a = ap.parse_args(argv)

    cfg = configparser.ConfigParser(interpolation=None)
    if not cfg.read(here(a.config), encoding="utf-8"):
        print("Settings file not found: %s" % here(a.config))
        return 2
    try:
        meters = load_meters(here(a.meters), a.only.split(",") if a.only else None)
    except ValueError as exc:
        print("STOP:", exc)
        return 2
    plans, info, notes = build_plans(cfg)
    print("Common collector %s" % __version__)
    for n in notes:
        print("  " + n)
    for p in plans:
        print("  plan %-9s every %4.0f s  %3d values  %d read request(s)  %s connection%s"
              % (p.name, p.interval_s, len(p.entries), len(jm.make_blocks(p.entries)), p.connection,
                 "  only " + ",".join(sorted(p.meters)) if p.meters else ""))
    print("  meters: " + ", ".join("%s (%s)" % (m["id"], m["host"]) for m in meters))
    if a.plans:
        for p in plans:
            print("\n[%s]" % p.name)
            if p.name in ("harmonics", "iharm"):
                print("  %d spectrum values, addresses %d-%d" % (len(p.entries), p.entries[0]["addr"], p.entries[-1]["addr"]))
                continue
            for e in p.entries:
                print("  %5d  %-22s %-5s %s" % (e["addr"], e["name"], e.get("unit", ""), e["path"]))
        return 0
    if not meters:
        print("No meter enabled in %s" % a.meters)
        return 2

    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        print("STOP: the common collector is already running on this PC. Only one copy may run.")
        return 3

    c = cfg["collector"]
    folder = here(a.data or c.get("data_folder", "data"))
    meta = {"collector": "common_collector", "version": __version__, "group": c.get("group", "1"),
            "map_file": os.path.basename(c.get("map_file", "")) if any(p.name != "core" for p in plans) else "none",
            "pc": socket.gethostname(), "started_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    store = DayStore(folder, plans, meta, min_free_gb=c.getfloat("min_free_gb", fallback=5))
    store.start()
    stop = threading.Event()
    store.status("all", "start", "version %s, plans %s, data in %s"
                 % (__version__, ", ".join("%s %d" % (p.name, len(p.entries)) for p in plans), folder))
    awake = keep_awake(True)
    if os.name == "nt" and not awake:
        store.status("all", "warning", "could not stop Windows from sleeping")

    uploader = None
    scfg = None
    if not a.no_upload:
        try:
            scfg = sciebo_upload.load_config(here(a.sciebo))
        except Exception as exc:                 # a broken sciebo.ini must never stop the recording
            store.status("sciebo", "config_error", "%s: %s" % (type(exc).__name__, exc))
            scfg = None
    if not a.no_upload and not a.test:
        if scfg and scfg["enabled"]:
            uploader = sciebo_upload.Uploader(folder, scfg, store.status, stop)
            uploader.start()
            store.status("sciebo", "upload_on", "every %.0f min" % scfg["every_min"])
        else:
            store.status("sciebo", "upload_off", "no %s (data stays on this PC)" % a.sciebo)

    # live file: last minutes, every minute (also without sciebo: then only data/live/campus_live.db on this PC)
    live_every = a.live_every if a.live_every is not None else (scfg["live_every_s"] if scfg else 60.0)
    live_min = scfg["live_minutes"] if scfg else 15
    # snapshot part (campus_live.db, campus_live_1min.csv, campus_history.db.gz):
    # runs inside the collector (default) or as its own program campus_snapshot.py (--no-snapshots here).
    separate = c.get("snapshots", "inside").strip().lower() == "separate"   # collector.ini [collector]
    if not (a.no_snapshots or separate) and live_every > 0 and (not a.test or a.live_every is not None):
        import campus_snapshot as snapshot
        snapshot.start(folder, scfg, meters, store.status, stop, upload=not a.no_upload,
                       live_every=live_every, live_min=live_min)

    # The voltage harmonics take about 3 s to read. They get their own connection ("second"),
    # so the 1-second values (incl. the 1-s current harmonics) never wait.
    main_plans = [p for p in plans if p.connection == "main"]
    harm_plans = [p for p in plans if p.connection == "second"]
    timeout = c.getfloat("timeout_s", fallback=2)
    readers = []
    for m in meters:
        mine = [p for p in main_plans if p.meters is None or m["id"] in p.meters]
        readers.append(MeterReader(m, mine, info, store, stop, timeout))
        if harm_plans:
            readers.append(MeterReader(m, harm_plans, [], store, stop, max(timeout, 10.0), tag="harmonics"))
    for r in readers:
        r.start()
    t_end = time.time() + a.test if a.test else None
    next_summary = time.time() + 60
    code = 0
    try:
        while True:
            time.sleep(0.5)
            if store.error or not store.is_alive():
                print("STOP: the database writer failed: %s" % store.error)
                code = 4
                break
            if t_end and time.time() >= t_end:
                break
            if time.time() >= next_summary:
                print(dt.datetime.now().strftime("%H:%M:%S") + " summary\n" + summary(readers, store))
                next_summary += 60
    except KeyboardInterrupt:
        print("Stopping ...")
    stop.set()
    for r in readers:
        r.join(5)
    store.status("all", "stop", "")
    store.close()
    keep_awake(False)
    print("Summary\n" + summary(readers, store))
    print("Data: %s" % folder)
    lock.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
