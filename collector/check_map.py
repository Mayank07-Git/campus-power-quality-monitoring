"""Check the Janitza address list against the core addresses on one meter (read-only, about 20 requests).

  python check_map.py                 uses meter R3105
  python check_map.py --meter R2115

It reads every core value (1000-1124) and every fast/slow value of the Janitza list twice, 3 s apart,
and finds which values are the same. Result:
  - on screen: each core address with the Janitza value it equals (or "no match")
  - maps/core_equivalents.csv: the confirmed pairs. campus_collector.py then reads those values only once.
  - maps/check_<meter>_<time>.csv: every value that was read, for the report.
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


class Echo:
    def status(self, meter, event, detail=""):
        print("  %s %s %s" % (meter, event, detail))


def one_round(reader, plans):
    out = {}
    for p in plans:
        got = reader._values(p.entries, reader.blocks[p.name])
        for e in p.entries:
            out[(p.name, e["addr"])] = got.get(e["addr"], float("nan"))
    return out


def close(a, b):
    if not (jm.is_number(a) and jm.is_number(b)):
        return None
    if abs(b) < 0.05:
        return None                                   # zero values cannot tell two signals apart
    return abs(a - b) / abs(b)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--meter", default="R3105")
    ap.add_argument("--config", default="collector.ini")
    ap.add_argument("--meters", default="meters.csv")
    a = ap.parse_args(argv)
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(col.here(a.config), encoding="utf-8")
    eq_path = col.here(cfg["collector"].get("equivalents_file", "maps/core_equivalents.csv"))
    cfg["collector"]["equivalents_file"] = "maps/__ignore__.csv"   # compare everything
    plans, _info, notes = col.build_plans(cfg, merge_fast=False)
    for n in notes:
        print(n)
    plans = [p for p in plans if p.name in ("core", "fast", "slow")]
    if len(plans) == 1:
        print("STOP: no Janitza list in maps/. Copy janitza-default_mappings.csv there first.")
        return 2
    meter = col.load_meters(col.here(a.meters), [a.meter])
    if not meter:
        print("Unknown meter", a.meter)
        return 2
    reader = col.MeterReader(meter[0], plans, [], Echo(), None)
    print("Reading %s (%s) twice ..." % (meter[0]["id"], meter[0]["host"]))
    r1 = one_round(reader, plans)
    time.sleep(3)
    r2 = one_round(reader, plans)
    reader.client.close()

    core = plans[0].entries
    others = [(p.name, e) for p in plans[1:] for e in p.entries]
    pairs, rows = [], []
    print("\n%-5s %-16s %12s   %-40s %12s  %s" % ("addr", "core name", "core value", "equals Janitza value", "value", "result"))
    for c in core:
        best = []
        for plan, e in others:
            d1 = close(r1[(plan, e["addr"])], r1[("core", c["addr"])])
            d2 = close(r2[(plan, e["addr"])], r2[("core", c["addr"])])
            if d1 is not None and d2 is not None and d1 < 0.002 and d2 < 0.002:
                best.append((d1 + d2, plan, e))
        best.sort(key=lambda x: x[0])
        cv = r2[("core", c["addr"])]
        if not best:
            print("%-5d %-16s %12.4g   %-40s %12s  no match" % (c["addr"], c["name"], cv, "-", ""))
            continue
        d, plan, e = best[0]
        ambiguous = len(best) > 1 and best[1][0] < 2 * d + 1e-6
        short, _ = jm.short_name(e["path"])
        result = "AMBIGUOUS" if ambiguous else ("same name" if short == c["name"] else "name differs: %s" % short)
        print("%-5d %-16s %12.4g   %-40s %12.4g  %s" % (c["addr"], c["name"], cv, e["path"][-40:], r2[(plan, e["addr"])], result))
        if not ambiguous:
            pairs.append({"path": e["path"], "core_address": c["addr"], "core_name": c["name"], "janitza_short_name": short,
                          "janitza_address": e["addr"], "rel_diff": "%.5f" % (d / 2)})
    for plan, e in others:
        rows.append({"plan": plan, "address": e["addr"], "path": e["path"], "name": e["name"],
                     "value_1": r1[(plan, e["addr"])], "value_2": r2[(plan, e["addr"])]})
    for c in core:
        rows.append({"plan": "core", "address": c["addr"], "path": c["path"], "name": c["name"],
                     "value_1": r1[("core", c["addr"])], "value_2": r2[("core", c["addr"])]})

    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M")
    os.makedirs(os.path.dirname(eq_path), exist_ok=True)
    detail = os.path.join(os.path.dirname(eq_path), "check_%s_%s.csv" % (meter[0]["id"], stamp))
    with open(detail, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    with open(eq_path, "w", newline="", encoding="utf-8") as f:
        f.write("# written by check_map.py on %s, meter %s. Delete this file to read everything again.\n" % (stamp, meter[0]["id"]))
        w = csv.DictWriter(f, fieldnames=["path", "core_address", "core_name", "janitza_short_name", "janitza_address", "rel_diff"])
        w.writeheader()
        w.writerows(pairs)
    refused = len(reader.bad)
    print("\n%d of %d core values confirmed by the Janitza list. %d Janitza value(s) refused by the meter."
          % (len(pairs), len(core), refused))
    print("Written: %s\n         %s" % (os.path.relpath(eq_path, col.HERE), os.path.relpath(detail, col.HERE)))
    print("Send both files (and a photo of this screen) to the team.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
