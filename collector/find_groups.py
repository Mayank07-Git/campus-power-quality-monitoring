"""Find which virtual meter group holds a measurement (e.g. the PE / earth current on R3236). Read-only.

  py find_groups.py                    meter R3236 (default)
  py find_groups.py --meter R2115

It reads, twice and 3 s apart, for every virtual meter group 1-32 of ONE meter:
  the group name (text) and the current of I1, I2, I3, I4 (IRms, in A).
That is about 70 read requests in total, function code 03 only, like the collector.
Result:
  - on screen: every group that has a name or a current above 0.001 A
  - maps/groups_<meter>_<time>.csv: everything that was read, for the report
The collector can keep running meanwhile (the meters accept several connections).
"""
import argparse
import configparser
import csv
import datetime as dt
import os
import sys
import time

import campus_collector as col
import janitza_map as jm
import modbus_ro


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--meter", default="R3236")
    ap.add_argument("--config", default="collector.ini")
    ap.add_argument("--meters", default="meters.csv")
    ap.add_argument("--groups", type=int, default=32)
    ap.add_argument("--out", default="maps", help="folder for the result CSV (default: maps)")
    a = ap.parse_args(argv)
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(col.here(a.config), encoding="utf-8")
    map_path = col.here(cfg["collector"].get("map_file", "maps/janitza-default_mappings.csv"))
    if not os.path.exists(map_path):
        print("STOP: no Janitza list at %s" % map_path)
        return 2
    meter = col.load_meters(col.here(a.meters), [a.meter])
    if not meter:
        print("Unknown meter", a.meter)
        return 2
    m = meter[0]
    entries = jm.load_map(map_path)
    names = {g: jm.select(entries, ["Device/VirtualMeter/Group%d/Name" % g]) for g in range(1, a.groups + 1)}
    currents = {g: jm.select(entries, ["Device/VirtualMeter/Group%d/I?/IRms" % g]) for g in range(1, a.groups + 1)}
    client = modbus_ro.ReadOnlyClient(m["host"], m["port"], m["unit_id"], 3.0)
    print("Reading groups 1-%d of %s (%s) twice, read-only ..." % (a.groups, m["id"], m["host"]))

    def read_text(e):
        try:
            return jm.decode(client.read(e["addr"], min(e["regs"], 120)), "s")
        except modbus_ro.ModbusError as exc:
            return "(refused: %s)" % exc

    def read_float(e):
        try:
            return jm.decode(client.read(e["addr"], e["regs"]), e["fmt"])
        except modbus_ro.ModbusError:
            return float("nan")

    rows = []
    rounds = []
    for r in range(2):
        vals = {}
        for g in range(1, a.groups + 1):
            for e in currents[g]:
                vals[e["path"]] = read_float(e)
        rounds.append(vals)
        if r == 0:
            time.sleep(3)
    texts = {g: (read_text(names[g][0]) if names[g] else "") for g in range(1, a.groups + 1)}
    client.close()

    print("\n%-6s %-28s %10s %10s %10s %10s" % ("group", "name", "I1 (A)", "I2 (A)", "I3 (A)", "I4 (A)"))
    shown = 0
    for g in range(1, a.groups + 1):
        cur = [(e["path"], rounds[0][e["path"]], rounds[1][e["path"]]) for e in currents[g]]
        active = any(jm.is_number(v) and abs(v) > 0.001 for _, v1, v2 in cur for v in (v1, v2))
        for path, v1, v2 in cur:
            rows.append({"meter": m["id"], "group": g, "group_name": texts[g], "path": path,
                         "address": next(e["addr"] for e in currents[g] if e["path"] == path),
                         "value_1": v1, "value_2": v2})
        if active or (texts[g] and not texts[g].startswith("(refused")):
            vals = ["%10.4f" % v2 if jm.is_number(v2) else "%10s" % "-" for _, _, v2 in cur]
            print("%-6d %-28s %s" % (g, texts[g][:28], " ".join(vals)))
            shown += 1
    if not shown:
        print("  no group with a name or a current")
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M")
    out = col.here(os.path.join(a.out, "groups_%s_%s.csv" % (m["id"], stamp)))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print("\nWritten: %s" % os.path.relpath(out, col.HERE))
    print("Send this file and a photo of the screen to the team. Group 1 is what we record already.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
