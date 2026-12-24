"""Daily NILM analysis (not real time) and the maintenance values made from it.

Once a day is complete in the database, its 1-s data is analysed one time and the result is saved as
<state folder>/nilm/YYYY-MM-DD.json. The pages only read these small files. New rules or a new model -> all days again.

Maintenance uses two things we recognise well, not every guessed name:
  repeating loads  a heating load that switches by itself in quiet hours (night, weekend): run time, pause, power
  night use        mean power 01:00-05:00 of each meter
Both are compared with a FIXED reference (the first days), so a slow change is not hidden by a moving average.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd

import devices as dv
import eventlog
from alerts import day_type

LEARN_DAYS = 5        # days for the reference of a repeating load
LEARN_NIGHTS = 10     # nights for the reference of the night use
CHECK_DAYS = 3        # so many days in a row outside the normal range -> "check"
MIN_RANGE = 0.15      # the normal range is never narrower than +-15 %
MIN_COVER = 0.9       # a meter day counts from 90 % of its seconds
QUIET = (21, 6)       # nobody makes coffee between 21:00 and 06:00


def version() -> str:
    """Changes with the rules and with the model: old results are then computed again."""
    h = hashlib.sha1(Path(dv.__file__).read_bytes())
    if dv.MODEL_FILE.exists():
        h.update(dv.MODEL_FILE.read_bytes())
    return h.hexdigest()[:10]


def folder() -> Path:
    p = Path(eventlog.folder()) / "nilm"
    p.mkdir(parents=True, exist_ok=True)
    return p


# ---- one day --------------------------------------------------------------------------------
def analyse(load, day: dt.date, meters) -> dict:
    """load(meter, day) -> wide 1-s table with local time as index (no time zone)."""
    out = dict(day=str(day), version=version(), cover={}, steps={}, runs=[], again=[])
    for m in meters:
        w = load(m, day)
        out["cover"][m] = round(min(1.0, len(w) / 86400), 3)
        if len(w) < 600:
            continue
        ev = dv.events(w, m)
        n = ev["type"].value_counts()
        out["steps"][m] = {k: int(n.get(k, 0)) for k in dv.TYPES}
        r = dv.runs(ev, w.index[-1].floor("s"), dv.prepare(w))
        for x in r[r["off"].notna()].itertuples():
            out["runs"].append(dict(meter=m, on=str(x.on)[:19], off=str(x.off)[:19], phases=x.phases, type=x.type, sure=bool(x.sure),
                                    w=round(x.w, 1), minutes=round(x.minutes, 3), kwh=round(x.kwh, 4)))
        for x in dv.repeated_unknown(ev).itertuples():
            out["again"].append(dict(meter=m, phases=x.phases, w=round(x.w, 1), times=int(x.times), last=str(x.last)[:19]))
    return out


def save(res: dict) -> None:
    p = folder() / f"{res['day']}.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(res), encoding="utf-8")
    os.replace(tmp, p)


def load_day(day) -> dict | None:
    try:
        return json.loads((folder() / f"{day}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def ready_days() -> list[dt.date]:
    out = []
    for p in folder().glob("????-??-??.json"):
        try:
            out.append(dt.date.fromisoformat(p.stem))
        except ValueError:
            pass
    return sorted(out)


def missing_days(days) -> list[dt.date]:
    """Recorded, complete days without an up-to-date result; newest first, so the page is useful at once."""
    v = version()
    return [d for d in sorted(days, reverse=True) if (load_day(d) or {}).get("version") != v]


def update(load, days, meters) -> int:
    todo = missing_days(days)
    for d in todo:
        save(analyse(load, d, meters))
    return len(todo)


def all_runs(days=None) -> pd.DataFrame:
    rows = []
    for d in days or ready_days():
        res = load_day(d)
        for r in (res or {}).get("runs", []):
            rows.append(dict(r, day=d, cover=res["cover"].get(r["meter"], 0)))
    df = pd.DataFrame(rows, columns=["meter", "on", "off", "phases", "type", "sure", "w", "minutes", "kwh", "day", "cover"])
    df["on"], df["off"] = pd.to_datetime(df["on"]), pd.to_datetime(df["off"])
    return df


# ---- maintenance ----------------------------------------------------------------------------
def normal_range(ref) -> tuple[float, float]:
    ref = np.asarray(ref, dtype=float)
    mid = float(np.median(ref))
    half = max(MIN_RANGE * mid, 3 * 1.4826 * float(np.median(np.abs(ref - mid))))
    return mid - half, mid + half


def judge(values: pd.Series, learn: int, high_only: bool = False) -> dict:
    """values: one number per day, oldest first. Status: learning, normal, watch (last day outside), check (3 days in a row)."""
    v = values.dropna()
    if len(v) <= learn:
        return dict(status="learning", low=None, high=None, last=float(v.iloc[-1]) if len(v) else None, days_out=0)
    low, high = normal_range(v.iloc[:learn])
    late = v.iloc[learn:]
    bad = (late > high) | ((late < low) & (not high_only))
    n = 0
    for b in bad.iloc[::-1]:
        if not b:
            break
        n += 1
    return dict(status="check" if n >= CHECK_DAYS else "watch" if n else "normal", low=low, high=high,
                last=float(v.iloc[-1]), days_out=n)


WORST = ("check", "watch", "learning", "normal")


def is_quiet(t: pd.Timestamp) -> bool:
    return t.hour >= QUIET[0] or t.hour < QUIET[1] or day_type(t.date()) == "off"


def repeating_loads(runs: pd.DataFrame, today: dt.date | None = None) -> list[dict]:
    """Heating loads that switch by themselves in quiet hours on at least 3 days, always for nearly the same time."""
    h = runs[(runs["type"] == "heater") & runs["minutes"].between(0.25, 15) & (runs["cover"] >= 0.3)].copy()
    if h.empty:
        return []
    h["sec"] = h["minutes"] * 60
    h["quiet"] = [is_quiet(t) for t in h["on"]]
    out = []
    for (m, ph), g in h.groupby(["meter", "phases"]):
        q = g[g["quiet"]].sort_values("w")
        while len(q):
            mid = q["w"].iloc[len(q) // 2]
            like = q[(q["w"] - mid).abs() <= 0.08 * mid]
            q = q.drop(like.index)
            sec = float(like["sec"].median())
            like = like[(like["sec"] - sec).abs() <= 0.6 * sec].sort_values("on")
            spread = float((like["sec"] - sec).abs().median()) / sec
            if like["day"].nunique() < 3 or spread > 0.15:
                continue
            gap = like["on"].diff().dt.total_seconds() / 3600
            like = like.assign(gap=gap.where(gap < 12))
            daily = like.groupby("day").agg(sec=("sec", "median"), gap=("gap", "median"), w=("w", "median"))
            full = g[((g["w"] - mid).abs() <= 0.08 * mid) & (g["sec"] >= 0.6 * sec)]     # all hours; much shorter = another device
            parts = {k: judge(daily[k], LEARN_DAYS) for k in ("sec", "gap", "w")}
            status = min((parts[k]["status"] for k in parts if parts[k]["status"] != "learning"), key=WORST.index, default="learning")
            if parts["sec"]["status"] == "learning":
                status = "learning"
            last = full["on"].max()
            if today and (today - last.date()).days > CHECK_DAYS:
                status = "gone"
            days = full["day"].nunique()
            out.append(dict(meter=m, phases=ph, w=float(like["w"].median()), sec=sec, gap=float(like["gap"].median()),
                            runs=len(full), days=days, hours=float(full["minutes"].sum() / 60), kwh=float(full["kwh"].sum()),
                            last=last, status=status, parts=parts, daily=daily))
    return sorted(out, key=lambda x: (x["meter"], x["phases"]))


def run_in_range(run, loads: list[dict]) -> str | None:
    """Run time of one run against the normal range of its repeating load: in, out, learning. None = no known repeating load."""
    sec = run.minutes * 60
    for x in loads:
        same = x["meter"] == run.meter and x["phases"] == run.phases and abs(run.w - x["w"]) <= 0.08 * x["w"]
        if run.type == "heater" and same and 0.6 * x["sec"] <= sec <= 900:
            p = x["parts"]["sec"]
            return "learning" if p["low"] is None else "in" if p["low"] <= sec <= p["high"] else "out"
    return None


def night_use(night: pd.DataFrame) -> list[dict]:
    """night: index day, one column per meter, W. Only a rise is reported: lower use at night is no fault."""
    out = []
    for m in night.columns:
        j = judge(night[m], LEARN_NIGHTS, high_only=True)
        v = night[m].dropna()
        out.append(dict(meter=m, normal=float(v.iloc[:LEARN_NIGHTS].median()) if len(v) else None, **j))
    return out


# ---- energy KPIs ----------------------------------------------------------------------------
KPIS = ("kwh_work", "kwh_off", "base_w", "base_share", "peak_kw", "load_factor", "phase_max")


def energy_kpis(minute: pd.DataFrame, end: dt.date, days: int = 7) -> pd.DataFrame:
    """minute: t (local), meter_id, p_total_w, p_l1_w..p_l3_w as 1-min means. The `days` complete days before `end`."""
    d = minute.copy()
    d["day"] = d["t"].dt.date
    d = d[(d["day"] >= end - dt.timedelta(days=days)) & (d["day"] < end)]
    rows = {}
    for m, g in d.groupby("meter_id"):
        n = g.groupby("day").size()
        g = g[g["day"].isin(n[n >= 1380].index)]
        if g.empty:
            continue
        kwh = g.groupby("day")["p_total_w"].mean() * 24 / 1000
        work = [x for x in kwh.index if day_type(x) == "work"]
        off = [x for x in kwh.index if day_type(x) == "off"]
        base = float(g[g["t"].dt.hour.between(1, 4)]["p_total_w"].mean())
        q = g.set_index("t")["p_total_w"].resample("15min").mean() / 1000          # 15-min demand, as in German tariffs
        ph = g[["p_l1_w", "p_l2_w", "p_l3_w"]].mean()
        rows[m] = dict(days=len(kwh), kwh_work=float(kwh[work].mean()) if work else np.nan, kwh_off=float(kwh[off].mean()) if off else np.nan,
                       base_w=base, base_share=base * 24 / 1000 / float(kwh.mean()) * 100, peak_kw=float(q.max()), peak_t=q.idxmax(),
                       load_factor=float(kwh.mean()) / 24 / float(q.max()) * 100,
                       phase=ph.idxmax()[2:4].upper(), phase_max=float(ph.max() / ph.sum() * 100) if ph.sum() > 0 else np.nan)
    return pd.DataFrame(rows).T
