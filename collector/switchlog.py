"""Switching log for NILM sessions: press a key + Enter at the moment you flip a switch.

Plain Python, no packages. Writes the time in UTC, the same clock as logger.py, so the
switch times line up with the meter data.

  python switchlog.py                       # default devices, see DEVICES below
  python switchlog.py --devices k=kettle,f=fan,c=charger
  python switchlog.py --on lights           # devices that are already ON when you start

While it runs:
  k + Enter   kettle switched (on if it was off, off if it was on)
  x + Enter   the last line was a mistake (marked, not deleted)
  q + Enter   quit
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import sys
from pathlib import Path

DEVICES = "k=kettle,l=lights,p=projector,f=fan,c=charger"


def parse_devices(text: str) -> dict[str, str]:
    out = {}
    for part in text.split(","):
        key, _, name = part.strip().partition("=")
        if key and name:
            out[key.strip().lower()] = name.strip()
    return out


def now() -> tuple[str, str]:
    t = dt.datetime.now(dt.timezone.utc)
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z"), t.astimezone().strftime("%H:%M:%S")


def run(devices: dict[str, str], already_on: set[str], out: Path, read=input, write=print) -> int:
    state = {name: (name in already_on) for name in devices.values()}
    out.parent.mkdir(parents=True, exist_ok=True)
    new = not out.exists()
    count = 0
    with open(out, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["ts_utc", "local_time", "device", "action"])
        write("Keys: " + "  ".join(f"{k}={n}" for k, n in devices.items()) + "  x=last line wrong  q=quit")
        write("Press the key + Enter at the moment you flip the switch.")
        while True:
            write("  now ON: " + (", ".join(n for n, on in state.items() if on) or "nothing"))
            try:
                key = read("> ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                break
            if key == "q":
                break
            ts, local = now()
            if key == "x":
                w.writerow([ts, local, "-", "last line wrong"])
                f.flush()
                write(f"{local}  marked the last line as wrong")
                continue
            if key not in devices:
                write(f"unknown key '{key}'")
                continue
            name = devices[key]
            state[name] = not state[name]
            action = "on" if state[name] else "off"
            w.writerow([ts, local, name, action])
            f.flush()
            count += 1
            write(f"{local}  {name} {action}")
    write(f"{count} switches written to {out}")
    return count


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Switching log for NILM sessions")
    ap.add_argument("--devices", default=DEVICES, help="key=name pairs, comma separated")
    ap.add_argument("--on", default="", help="devices already ON at the start, comma separated names")
    ap.add_argument("--out", default="", help="default: switch_logs/switch_log_<date>.csv")
    args = ap.parse_args(argv)
    devices = parse_devices(args.devices)
    already_on = {n.strip() for n in args.on.split(",") if n.strip()}
    unknown = already_on - set(devices.values())
    if unknown:
        print(f"--on names not in the device list: {', '.join(sorted(unknown))}")
        return 2
    out = Path(args.out) if args.out else Path(__file__).resolve().parent / "switch_logs" / f"switch_log_{dt.date.today()}.csv"
    run(devices, already_on, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
