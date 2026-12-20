"""Small append-only logs kept on the dashboard machine (not in git, not in sciebo).

acks.csv   - acknowledgements and shelving of smart alerts (who, when, reason, note)
audit.csv  - sign-in, sign-out, password changes, downloads (who, when, from where)
alarms.csv - every change of a meter's smart-alert level (normal -> notice -> warning -> alarm and back)

Folder: $ITS_STATE_DIR, else dashboard/state/ (ignored by git).
"""
from __future__ import annotations

import csv
import datetime as dt
import os
import threading

import pandas as pd

FIELDS = {
    "audit": ["t", "user", "role", "event", "detail", "ip"],
    "alarms": ["t", "meter", "from", "to", "hard", "signals", "causes"],
    "acks": ["t", "meter", "action", "level", "reason", "note", "user", "role", "until", "signals"],
}
_lock = threading.Lock()


def folder() -> str:
    d = os.environ.get("ITS_STATE_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "state")
    os.makedirs(d, exist_ok=True)
    return d


def path(kind: str) -> str:
    return os.path.join(folder(), f"{kind}.csv")


def append(kind: str, **row) -> None:
    """Add one line; never raises (a log must not break the dashboard)."""
    try:
        row.setdefault("t", dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        p = path(kind)
        with _lock:
            new = not os.path.isfile(p)
            with open(p, "a", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=FIELDS[kind], extrasaction="ignore")
                if new:
                    w.writeheader()
                w.writerow({k: ("" if row.get(k) is None else str(row.get(k))) for k in FIELDS[kind]})
    except OSError:
        pass


def read(kind: str, days: int | None = 30) -> pd.DataFrame:
    """Newest first; only the last `days` days (None = all)."""
    p = path(kind)
    if not os.path.isfile(p):
        df = pd.DataFrame(columns=FIELDS[kind], dtype=str)
        df["t"] = pd.to_datetime(df["t"])
        return df
    df = pd.read_csv(p, dtype=str, keep_default_na=False)
    df["t"] = pd.to_datetime(df["t"], errors="coerce")
    df = df.dropna(subset=["t"])
    if days is not None:
        df = df[df["t"] >= pd.Timestamp.now() - pd.Timedelta(days=days)]
    return df.sort_values("t", ascending=False).reset_index(drop=True)


def last_levels() -> dict[str, str]:
    """Level of each meter at its newest alarm-log line (so a restart does not log 'normal' again)."""
    df = read("alarms", None)
    return {} if df.empty else df.drop_duplicates("meter").set_index("meter")["to"].to_dict()
