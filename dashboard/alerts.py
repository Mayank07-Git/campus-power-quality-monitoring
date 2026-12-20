"""Smart alerts: a 'breathing' normal band per signal, and one status per meter (decision matrix).

How it works, in four steps (the same words as on the dashboard):
1. Comparable days: the last HISTORY_DAYS days of the same day type as today (working day, or weekend/holiday).
2. For every 10-minute slot of the day: expected value = mean of those days at that slot,
   band = expected +/- K x standard deviation. A day that was itself abnormal (more than K standard deviations
   away from the other days) is left out, so an earlier fault does not widen the band. A minimum width keeps very steady signals from alarming on noise.
3. A signal deviates when its 1-min values stay outside the band for at least MIN_MINUTES in a row.
4. Decision matrix per meter: hard limit -> alarm, >= 2 deviating signals -> warning, 1 -> notice, none -> normal.
   Simple rules on which signals deviate together give a likely cause.
No machine learning: everything is a mean and a standard deviation of past days.
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

HISTORY_DAYS = 10          # comparable days the band is learned from
MIN_DAYS = 5               # fewer comparable days -> "learning", no alerts for that signal
K = 3.0                    # band half-width in standard deviations
MIN_MINUTES = 15           # minutes outside the band before a signal counts as deviating
SLOT_MIN = 10              # band resolution (minutes)

# signals with a band (load side). Voltage, frequency and THD-U are judged by fixed EN 50160 limits instead.
BAND_SIGNALS = {
    "p_l1_w": "W", "p_l2_w": "W", "p_l3_w": "W",
    "i_l1_a": "A", "i_l2_a": "A", "i_l3_a": "A", "i_n_a": "A",
    "thd_i_l1_pct": "%", "thd_i_l2_pct": "%", "thd_i_l3_pct": "%",
}
CAMPUS_SIGNALS = ["p_total_w", "p_l1_w", "p_l2_w", "p_l3_w"]    # summed over the five meters for the overview chart
MIN_HALF = {"W": 100.0, "A": 0.5, "%": 3.0}                       # smallest band half-width per unit
MIN_REL = 0.10                                                     # ... or 10 % of the expected value, whichever is larger
DROP_SHARE = 0.5      # power "below normal" only counts when it falls under half of the expected value

# Days that behave like a Sunday: NRW public holidays and the TH Koeln Christmas break.
# Assumption: break 24.12.2026-01.01.2027; check against the official TH Koeln calendar and extend as needed.
HOLIDAYS = {dt.date(2026, 12, d) for d in range(24, 32)} | {
    dt.date(2027, 1, 1), dt.date(2027, 3, 26), dt.date(2027, 3, 29), dt.date(2027, 5, 1), dt.date(2027, 5, 6),
    dt.date(2027, 5, 17), dt.date(2027, 5, 27), dt.date(2027, 10, 3), dt.date(2027, 11, 1),
    dt.date(2027, 12, 25), dt.date(2027, 12, 26)}


def day_type(d: dt.date) -> str:
    """'work' (Mon-Fri) or 'off' (weekend, public holiday, Christmas break)."""
    return "off" if d.weekday() >= 5 or d in HOLIDAYS else "work"


def comparable_days(days, day: dt.date, n: int = HISTORY_DAYS) -> list[dt.date]:
    """The last n dates before `day` with the same day type, newest first."""
    want = day_type(day)
    return sorted({d for d in days if d < day and day_type(d) == want}, reverse=True)[:n]


def _robust_stats(v: np.ndarray, floor_sd: float = 0.0) -> tuple[float, float, int]:
    """Mean and standard deviation of the comparable days, without days that were themselves abnormal.

    Each day is compared with the OTHER days: more than K standard deviations away from them -> left out.
    (Comparing with all days including itself would never catch a single bad day among 10: it inflates the
    standard deviation it is measured against.) floor_sd keeps very steady signals from flagging tiny noise.
    """
    v = v[~np.isnan(v)]
    if len(v) == 0:
        return np.nan, np.nan, 0
    if len(v) >= 4:
        keep = np.ones(len(v), dtype=bool)
        for i in range(len(v)):
            others = np.delete(v, i)
            if abs(v[i] - others.mean()) > K * max(others.std(ddof=0), floor_sd):
                keep[i] = False
        if keep.sum() >= 3:
            v = v[keep]
    return float(v.mean()), float(v.std(ddof=0)), int(len(v))


def bands(hist: pd.DataFrame, day: dt.date, units: dict[str, str] | None = None) -> pd.DataFrame:
    """Normal band per meter, signal and 10-min slot for `day`.

    hist: columns meter_id, signal, t (local time, tz-aware or naive local), avg  -- 10-min means of past days.
    Returns meter_id, signal, slot, mean, std, lo, hi, n_days.
    """
    units = units or BAND_SIGNALS
    cols = ["meter_id", "signal", "slot", "mean", "std", "lo", "hi", "n_days"]
    if hist.empty:
        return pd.DataFrame(columns=cols)
    h = hist.copy()
    t = pd.to_datetime(h["t"])
    h["date"] = t.dt.date
    h["slot"] = (t.dt.hour * 60 + t.dt.minute) // SLOT_MIN
    days = comparable_days(h["date"].unique(), day)
    h = h[h["date"].isin(days)]
    if h.empty:
        return pd.DataFrame(columns=cols)
    per_day = h.groupby(["meter_id", "signal", "slot", "date"])["avg"].mean().reset_index()
    rows = []
    for (m, s, slot), g in per_day.groupby(["meter_id", "signal", "slot"]):
        unit = units.get(s, "W")
        mean, std, n = _robust_stats(g["avg"].to_numpy(dtype=float), MIN_HALF.get(unit, 0.0) / K)
        half = max(K * std, MIN_HALF.get(unit, 0.0), MIN_REL * abs(mean)) if n else np.nan
        lo = max(mean - half, 0.0) if unit in ("W", "A", "%") else mean - half   # P, I and THD cannot go below 0 here
        rows.append((m, s, slot, mean, std, lo, mean + half, n))
    return pd.DataFrame(rows, columns=cols)


def counts(signal: str, direction: str, value: float, expected: float) -> bool:
    """Which deviations mean something. Less current or less distortion is never a fault;
    less power only when it drops below half of the expected value (something switched off or a supply problem)."""
    if direction == "up":
        return True
    if signal.startswith("p_"):
        return value < DROP_SHARE * expected
    return False


def deviations(today: pd.DataFrame, band: pd.DataFrame, min_minutes: int = MIN_MINUTES,
               day: dt.date | None = None) -> pd.DataFrame:
    """Signals whose newest 1-min values have been outside their band for >= min_minutes in a row.

    today: columns meter_id, signal, t (local), avg  -- 1-min means of today.
    Returns meter_id, signal, since, minutes, value, expected, lo, hi, direction ('up' / 'down').
    """
    cols = ["meter_id", "signal", "since", "minutes", "value", "expected", "lo", "hi", "direction"]
    if today.empty or band.empty:
        return pd.DataFrame(columns=cols)
    d = today.copy()
    t = pd.to_datetime(d["t"])
    if day is None:
        d["slot"] = (t.dt.hour * 60 + t.dt.minute) // SLOT_MIN
    else:                                           # minutes before midnight of `day` get negative slots (yesterday's band)
        mid = pd.Timestamp(dt.datetime.combine(day, dt.time(0)))
        tt = t.dt.tz_localize(None) if t.dt.tz is not None else t
        d["slot"] = ((tt - mid).dt.total_seconds() // 60 // SLOT_MIN).astype(int)
    d = d.merge(band[band["n_days"] >= MIN_DAYS], on=["meter_id", "signal", "slot"], how="inner")
    out = []
    for (m, s), g in d.sort_values("t").groupby(["meter_id", "signal"]):
        above = (g["avg"] > g["hi"]).to_numpy()
        below = (g["avg"] < g["lo"]).to_numpy()
        for flag, direction in ((above, "up"), (below, "down")):
            run = 0
            for f in flag[::-1]:                    # consecutive outside minutes ending at the newest minute
                if not f:
                    break
                run += 1
            if run >= min_minutes and counts(s, direction, float(g["avg"].iloc[-1]), float(g["mean"].iloc[-1])):
                last = g.iloc[-1]
                out.append((m, s, g["t"].iloc[-run], run, float(last["avg"]), float(last["mean"]),
                            float(last["lo"]), float(last["hi"]), direction))
    return pd.DataFrame(out, columns=cols)


MIN_CURRENT_THD = 2.0      # A: below this, THD-I in % says little (small current -> large %), so it does not count


def drop_low_current_thd(devs: pd.DataFrame, today: pd.DataFrame, min_a: float = MIN_CURRENT_THD) -> pd.DataFrame:
    """THD-I deviations only count when the phase current is at least min_a (newest 1-min value)."""
    if devs.empty or today.empty:
        return devs
    last = today.sort_values("t").groupby(["meter_id", "signal"])["avg"].last()
    keep = []
    for r in devs.itertuples():
        if r.signal.startswith("thd_i_"):
            p = r.signal.split("_")[2]                                    # thd_i_l2_pct -> l2
            cur = last.get((r.meter_id, f"i_{p}_a"))
            keep.append(cur is not None and cur >= min_a)
        else:
            keep.append(True)
    return devs[keep].reset_index(drop=True)


def _phase(signal: str) -> str | None:
    for p in ("l1", "l2", "l3"):
        if f"_{p}_" in signal:
            return p
    return "n" if signal.startswith("i_n") else None


def likely_cause(devs: pd.DataFrame, now: dt.datetime) -> list[str]:
    """Rules on which signals deviate together -> keys of likely causes (texts in the dashboard's i18n)."""
    if devs.empty:
        return []
    up = {(r.signal, r.direction) for r in devs.itertuples()}
    sig = set(devs["signal"])
    causes = []
    quiet = now.hour < 6 or now.hour >= 20 or day_type(now.date()) == "off"
    for p in ("l1", "l2", "l3"):
        if (f"p_{p}_w", "up") in up and (f"i_{p}_a", "up") in up:
            causes.append(f"cause_left_on:{p.upper()}" if quiet else f"cause_new_load:{p.upper()}")
        elif ((f"p_{p}_w", "up") in up and (f"i_{p}_a", "down") in up) or \
                ((f"p_{p}_w", "down") in up and (f"i_{p}_a", "up") in up):
            causes.append(f"cause_check_meas:{p.upper()}")    # power and current move in opposite directions
    thd_up = any(s.startswith("thd_i_") and d == "up" for s, d in up)
    p_dev = any(s.startswith("p_") for s in sig)
    if (thd_up or ("i_n_a", "up") in up) and not p_dev:
        causes.append("cause_nonlinear")
    return causes


def meter_status(meters, devs: pd.DataFrame, hard: dict[str, list[str]], learning: set[str], now: dt.datetime) -> dict:
    """Decision matrix: one status per meter.

    alarm   - a hard limit (no data > 15 min, voltage outside 207-253 V)
    warning - two or more signals outside their band for >= 15 min
    notice  - one signal outside its band for >= 15 min
    learning- fewer than MIN_DAYS comparable days, the band is not ready
    normal  - none of the above
    """
    out = {}
    for m in meters:
        d = devs[devs["meter_id"] == m] if len(devs) else devs
        if hard.get(m):
            level = "alarm"
        elif len(d) >= 2:
            level = "warning"
        elif len(d) == 1:
            level = "notice"
        elif m in learning:
            level = "learning"
        else:
            level = "normal"
        out[m] = {"level": level, "hard": hard.get(m, []), "devs": d, "causes": likely_cause(d, now) if len(d) else []}
    return out


LEVEL_ORDER = {"alarm": 0, "warning": 1, "notice": 2, "learning": 3, "normal": 4}
