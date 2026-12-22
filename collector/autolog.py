"""Guided switching session: the script counts down, says ON / OFF, and writes the log by itself.

  python3 collector/autolog.py

Plain Python, no packages. Same log file and format as switchlog.py (UTC times).
The logged time is the moment the screen says NOW, so switch exactly then.
Ctrl+C during a series stops only that series, never the whole script.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import time
from pathlib import Path

# menu key: (device, seconds ON, seconds OFF, repeats)
SERIES = {"1": ("kettle", 30, 45, 5), "2": ("kettle", 30, 30, 3), "3": ("lights", 30, 45, 5),
          "4": ("projector", 120, 120, 3), "5": ("charger", 60, 60, 3)}


class Log:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            self._row(["ts_utc", "local_time", "device", "action"])

    def _row(self, row):
        with open(self.path, "a", newline="", encoding="utf-8") as f:     # opened per line: nothing is lost on a crash
            csv.writer(f).writerow(row)

    def add(self, device: str, action: str) -> str:
        t = dt.datetime.now(dt.timezone.utc)
        local = t.astimezone().strftime("%H:%M:%S")
        self._row([t.isoformat(timespec="milliseconds").replace("+00:00", "Z"), local, device, action])
        return local


def countdown(seconds: int, text: str, tick: float):
    for s in range(seconds, 0, -1):
        print(f"\r   {text} in {s:3d} s " + ("\a" if s <= 3 else ""), end="", flush=True)
        time.sleep(tick)
    print("\r" + " " * 60 + "\r", end="")


def series(log: Log, device: str, on_s: int, off_s: int, n: int, tick: float = 1.0) -> int:
    """Run n ON/OFF cycles. Returns the number of finished cycles."""
    is_on, done = False, 0
    log.add("-", f"note: start series {device} x{n}")
    try:
        countdown(10, f"get ready: {device} ON", tick)
        for k in range(1, n + 1):
            t = log.add(device, "on")
            is_on = True
            print(f"\a>>> {k}/{n}  SWITCH {device.upper()} ON  NOW   ({t})", flush=True)
            countdown(on_s, "switch OFF", tick)
            t = log.add(device, "off")
            is_on, done = False, k
            print(f"\a>>> {k}/{n}  SWITCH {device.upper()} OFF NOW   ({t})", flush=True)
            countdown(off_s, "next ON" if k < n else "pause ends", tick)
        log.add("-", f"note: end series {device}, {done} cycles")
    except KeyboardInterrupt:
        print("\n   Series stopped.")
        if is_on:
            input(f"   Switch the {device} OFF, then press Enter at that moment: ")
            log.add(device, "off")
        log.add("-", f"note: series {device} stopped early after {done} cycles")
    return done


def ask(text: str, read=input) -> str:
    while True:
        try:
            return read(text).strip()
        except KeyboardInterrupt:
            print("\n   (still running, use q to quit)")


def place(log: Log):
    room = ask("Room number on the door: ")
    socket = ask("Socket label and position (e.g. HUV 4.16, next to door): ")
    log.add("-", f"note: room {room}, socket {socket}")
    return room, socket


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="", help="default: switch_logs/switch_log_<date>.csv")
    ap.add_argument("--tick", type=float, default=1.0, help=argparse.SUPPRESS)      # tests only
    a = ap.parse_args()
    log = Log(Path(a.out) if a.out else Path(__file__).resolve().parent / "switch_logs" / f"switch_log_{dt.date.today()}.csv")
    print(f"Log file: {log.path}")
    room, socket = place(log)
    while True:
        print(f"\nRoom {room} | socket {socket}")
        for k, (d, on_s, off_s, n) in SERIES.items():
            print(f"  {k} = {d} x{n}  ({on_s} s on, {off_s} s off, about {(n * (on_s + off_s) + 59) // 60} min)")
        print("  r = new room or socket    n = note    q = finish")
        c = ask("Choose: ").lower()
        if c in SERIES:
            d, on_s, off_s, n = SERIES[c]
            series(log, d, on_s, off_s, n, a.tick)
            miss = ask("Missed or late switches? Enter = none, or type the numbers (e.g. 2 4): ")
            if miss:
                log.add("-", f"note: missed or late in series {d}: {miss}")
            jump = ask("Which meter and phase jumped on the dashboard? (e.g. R3105 L1, Enter = not checked): ")
            if jump:
                log.add("-", f"note: dashboard jump for {d}: {jump}")
        elif c == "r":
            room, socket = place(log)
        elif c == "n":
            log.add("-", "note: " + ask("Note: "))
        elif c == "q":
            print(f"Finished. Log saved in {log.path}")
            return
        else:
            print("   Please type one of the keys shown.")


if __name__ == "__main__":
    main()
