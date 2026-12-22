"""NILM: guess the type of a load from its switching step in the 1-s data.

Three opinions, taken over from our earlier NILM project (PAC4200, SoSe 26):
  rules    simple limits (classify)
  model    random forest, trained on the laptop by nilm/train.py, stored as plain numbers in nilm_model.json
  matching one step can be two known loads switched together: compared with the loads we tested on this meter
A step that is far away from everything in the training data is "unknown" (new device), never a forced name.

An event = the power of one or more phases jumps and stays there. Its fingerprint:
  dp       size of the jump, all phases together (W)
  n_ph     number of phases that jump at the same moment
  q_ratio  change of reactive power / dp
  h_ratio  change of harmonic current / change of current (strongest phase)
The limits come from our own switching tests (22 Dec 2026: kettle, lights, projector on 5 meters).
Everything outside the limits is "unknown". A guess names a load TYPE, never one exact device or room.
"""
from __future__ import annotations

import json
from functools import lru_cache
from itertools import combinations
from pathlib import Path

import numpy as np
import pandas as pd

PH = ("l1", "l2", "l3")
SIGNALS = [f"{a}_{p}_{b}" for p in PH for a, b in (("p", "w"), ("q", "var"), ("i", "a"), ("thd_i", "pct"))]
MIN_W = 200          # smaller steps are not named: too many loads look the same
PHASE_W = 60         # a phase takes part in an event from this step size
TYPES = ("heater", "lights", "projector", "unknown")
MAX_ON_H = 12        # an ON without a matching OFF is dropped after this time
MAX_PARTED_H = 1     # the same for a step that was split into two loads: weaker proof, so only short runs count
MODEL_FILE = Path(__file__).with_name("nilm_model.json")
MIN_VOTE = 0.7       # share of the trees that must agree
EVENT_COLS = ["t", "sign", "dp", "dp_ph", "dq_ph", "phases", "n_ph", "q_ratio", "h_ratio", "vote", "type", "sure", "parted"]
RUN_COLS = ["on", "off", "phases", "type", "sure", "w", "minutes", "kwh"]


def steps(s: pd.Series, thr: float, w: int = 4, gap: int = 2) -> list[tuple[pd.Timestamp, float]]:
    """(time, size) of every lasting jump: median of w seconds after minus w seconds before."""
    before = s.rolling(w).median()
    d = (s.shift(-(w + gap - 1)).rolling(w).median() - before).to_numpy()
    hit = np.flatnonzero(np.abs(np.nan_to_num(d)) > thr)
    if not len(hit):
        return []
    cut = np.flatnonzero((np.diff(hit) > 1) | (np.diff(np.sign(d[hit])) != 0)) + 1
    v, out = s.to_numpy(), []
    for run in np.split(hit, cut):
        k = run[np.argmax(np.abs(d[run]))]
        a, b = max(0, k - 2), min(len(v), k + gap + 3)
        change = np.nan_to_num(np.diff(v[a:b]) * np.sign(d[k]))
        out.append((s.index[a + 1 + int(np.argmax(change))] if len(change) else s.index[k], float(d[k])))
    return out


def group(df: pd.DataFrame) -> list[tuple[pd.Timestamp, int, set]]:
    """Jumps of the three phases within 3 s and in the same direction are one event."""
    x = sorted((t, int(np.sign(v)), p) for p in PH for t, v in steps(df[f"p_{p}_w"], PHASE_W))
    ev: list = []
    for t, sg, p in x:
        if ev and (t - ev[-1][0]).total_seconds() <= 3 and sg == ev[-1][1]:
            ev[-1][2].add(p)
        else:
            ev.append((t, sg, {p}))
    return ev


def fingerprint(df: pd.DataFrame, i: int, sign: int) -> dict | None:
    """df: 1-s rows, i: row of the jump. Fluorescent lights need ~20 s after ON; OFF is immediate."""
    def change(after, before):
        x, y = df.iloc[i + after[0]: i + after[1]], df.iloc[max(0, i - before[0]): max(0, i - before[1]) + 1]
        return None if len(x) < 3 or len(y) < 3 else (x.median() - y.median()) * sign

    p = [f"p_{x}_w" for x in PH]
    d = change((4, 10), (24, 3) if sign < 0 else (8, 2))
    if sign > 0:
        late = change((18, 25), (8, 2))                 # switched off again within 25 s -> keep the early value
        if late is not None and d is not None and late[p].sum() >= 0.8 * d[p].sum():
            d = late
    if d is None:
        return None
    big = [x for x in PH if d[f"p_{x}_w"] > 50]
    if not big:
        return None
    dp = float(sum(d[f"p_{x}_w"] for x in big))
    top = max(big, key=lambda x: d[f"p_{x}_w"])
    di = d[f"p_{top}_w"] / 230
    return dict(dp=dp, dp_ph={x: float(d[f"p_{x}_w"]) for x in PH}, dq_ph={x: float(d[f"q_{x}_var"]) for x in PH},
                phases="+".join(x.upper() for x in big), n_ph=len(big),
                q_ratio=float(sum(d[f"q_{x}_var"] for x in big) / dp), h_ratio=float(d[f"ih_{top}"] / di))


# ---- model ----------------------------------------------------------------------------------
FEATURES = ("log_dp", "n_ph", "share", "q_ratio", "h_ratio")


def features(f: dict) -> np.ndarray:
    top = max(f["dp_ph"].values())
    return np.array([np.log10(max(f["dp"], 1.0)), f["n_ph"], top / f["dp"],
                     np.clip(f["q_ratio"], -1, 1), np.clip(f["h_ratio"], -1, 1.5)], dtype=float)


@lru_cache(maxsize=2)
def load_model(path: str = str(MODEL_FILE)) -> dict | None:
    try:
        m = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None                                     # no model file: the rules work alone
    m["trees"] = [{k: np.array(v) for k, v in t.items()} for t in m["trees"]]
    for k in ("known", "scale"):
        m[k] = np.array(m[k], dtype=float)
    return m


def forest_votes(m: dict, x: np.ndarray) -> np.ndarray:
    """Mean class share over all trees (same numbers as scikit-learn's predict_proba)."""
    out = np.zeros(len(m["classes"]))
    for t in m["trees"]:
        n = 0
        while t["left"][n] >= 0:
            n = t["left"][n] if x[t["feature"][n]] <= t["threshold"][n] else t["right"][n]
        out += t["share"][n]
    return out / len(m["trees"])


def is_new(m: dict, x: np.ndarray) -> bool:
    """New device: farther from every training step than `max_distance` (scaled features)."""
    return bool(np.sqrt((((m["known"] - x) / m["scale"]) ** 2).sum(axis=1)).min() > m["max_distance"])


def model_guess(m: dict | None, f: dict) -> tuple[str, float]:
    """(type or "unknown", share of trees that agree)"""
    x = features(f)
    if m is None or f["dp"] < MIN_W or np.isnan(x).any():
        return "unknown", 0.0
    v = forest_votes(m, x.astype(np.float32))
    k = int(np.argmax(v))
    return ("unknown" if v[k] < MIN_VOTE or is_new(m, x) else m["classes"][k]), float(v[k])


def combine(rule: tuple[str, bool], model: str) -> tuple[str, bool]:
    """The model is a second opinion: it confirms or rejects the rules, it never names a load alone.

    likely = both agree and the size was measured by us; possible = model not sure; conflict = unknown."""
    typ, sure = rule
    if model == typ:
        return typ, sure
    return (typ if model == "unknown" else "unknown"), False


def split(f: dict, loads: list[dict]) -> list[dict] | None:
    """Two tested loads of this meter that together explain the step (switched at the same moment)."""
    v = np.array([f["dp_ph"][p] for p in PH] + [f["dq_ph"][p] for p in PH])
    size = float(np.linalg.norm(v))
    best, err = None, 0.10 * size + 15
    for a, b in combinations(loads, 2):
        if a["type"] == b["type"]:
            continue
        e = float(np.linalg.norm(v - np.array(a["step"]) - np.array(b["step"])))
        if e < err:
            best, err = (a, b), e
    return list(best) if best else None


def classify(f: dict) -> tuple[str, bool]:
    """(type, sure). sure = inside the range we measured several times ourselves."""
    dp, n, q, h = f["dp"], f["n_ph"], f["q_ratio"], f["h_ratio"]
    if dp < MIN_W or pd.isna(q):
        return "unknown", False
    if n == 1 and 700 <= dp <= 3700 and abs(q) <= 0.04 and (pd.isna(h) or abs(h) <= 0.05):
        return "heater", bool(1700 <= dp <= 2400 and not pd.isna(h))
    if n == 1 and 280 <= dp <= 420 and -0.18 <= q <= -0.07 and 0.17 <= h <= 0.40:
        return "projector", False                      # tested in one room only
    if n == 1 and 280 <= dp <= 420 and pd.isna(h):
        return "unknown", False                        # projector or lights: only the harmonics tell them apart
    if dp <= 1600 and -0.28 <= q <= -0.06 and (pd.isna(h) or -0.05 <= h <= 0.17):
        return "lights", bool(n >= 2 and not pd.isna(h))
    return "unknown", False


def prepare(wide: pd.DataFrame) -> pd.DataFrame:
    """1-s grid, short gaps filled, harmonic current per phase from THD-I and I."""
    df = wide.reindex(columns=SIGNALS).astype("float64").groupby(wide.index.floor("s")).last()
    df = df.asfreq("1s").interpolate(limit=3, limit_area="inside")
    for p in PH:
        k = df[f"thd_i_{p}_pct"] / 100
        df[f"ih_{p}"] = df[f"i_{p}_a"] * k / np.sqrt(1 + k * k)
    return df


def events(wide: pd.DataFrame, meter: str | None = None) -> pd.DataFrame:
    """All switching events of one meter from MIN_W up, with a type guess each."""
    if len(wide) < 60:
        return pd.DataFrame(columns=EVENT_COLS)
    m = load_model()
    loads = m["loads"].get(meter, []) if m else []
    df, rows = prepare(wide), []
    for t, sg, _ in group(df):
        f = fingerprint(df, df.index.get_loc(t), sg)
        if not f or f["dp"] < MIN_W:
            continue
        guess, vote = model_guess(m, f)
        typ, sure = combine(classify(f), guess)
        two = split(f, loads) if loads else None
        if two and not sure:
            for x in two:                               # one step, two loads: two events
                ph = dict(zip(PH, x["step"][:3]))
                big = [p for p in PH if ph[p] > 50]
                rows.append(dict(t=t, sign=sg, dp=float(sum(ph[p] for p in big)), dp_ph=ph, dq_ph=dict(zip(PH, x["step"][3:])),
                                 phases="+".join(p.upper() for p in big), n_ph=len(big), q_ratio=np.nan, h_ratio=np.nan,
                                 vote=vote, type=x["type"], sure=False, parted=True))
            continue
        rows.append(dict(t=t, sign=sg, **f, vote=vote, type=typ, sure=sure, parted=False))
    return pd.DataFrame(rows, columns=EVENT_COLS)


def repeated_unknown(ev: pd.DataFrame, at_least: int = 4) -> pd.DataFrame:
    """Unknown steps that come back with nearly the same size on the same phases: worth finding and naming."""
    rows, left = [], ev[ev["type"] == "unknown"]
    while len(left):
        ref = left.iloc[0]
        like = left[(left["phases"] == ref["phases"]) & ((left["dp"] - ref["dp"]).abs() <= 0.08 * ref["dp"])
                    & ((left["q_ratio"] - ref["q_ratio"]).abs() <= 0.06)]
        if len(like) >= at_least:
            rows.append(dict(phases=ref["phases"], w=float(like["dp"].median()), times=len(like), last=like["t"].max()))
        left = left.drop(like.index.union([left.index[0]]))
    return pd.DataFrame(rows, columns=["phases", "w", "times", "last"]).sort_values("times", ascending=False)


def still_on(df: pd.DataFrame | None, on, end) -> bool:
    """A load can only be on while its phase carries at least its power. Catches a missed OFF."""
    if df is None:
        return True
    a, b = on.t + pd.Timedelta("5s"), end - pd.Timedelta("5s")
    for p, w in on.dp_ph.items():
        if w <= 50:
            continue
        s = df.loc[a:b, f"p_{p}_w"]
        if len(s) and s.rolling(5, min_periods=1).median().min() < 0.75 * w:
            return False
    return True


def match(a: str, b: str) -> bool:
    """ON and OFF must be the same type. Exception: lights start in stages, so one unclear side is allowed."""
    return a == b or {a, b} == {"lights", "unknown"}


def runs(ev: pd.DataFrame, now: pd.Timestamp, df: pd.DataFrame | None = None) -> pd.DataFrame:
    """Pair every OFF with the latest ON of the same phases and nearly the same size -> run time and energy.

    df: the 1-s data of the meter, to check that the load could really have been on all the time.
    An ON without an OFF is listed as running (off = NaT) only when the data still allows it."""
    rows, open_ = [], []

    def close(on, off):
        types = {on.type} if off is None else {on.type, off.type}
        typ = on.type if len(types) == 1 else "lights"
        sure = bool(on.sure and (off is None or (off.sure and len(types) == 1)))
        w = on.dp if off is None else (on.dp + off.dp) / 2
        h = ((now if off is None else off.t) - on.t).total_seconds() / 3600
        rows.append(dict(on=on.t, off=pd.NaT if off is None else off.t, phases=on.phases, type=typ, sure=sure,
                         w=w, minutes=h * 60, kwh=w * h / 1000))

    def fresh(o, t):
        return (t - o.t).total_seconds() < (MAX_PARTED_H if o.parted else MAX_ON_H) * 3600

    for e in ev.itertuples():
        open_ = [o for o in open_ if fresh(o, e.t)]
        if e.sign > 0:
            open_.append(e)
            continue
        fit = [o for o in open_ if o.phases == e.phases and match(o.type, e.type) and abs(o.dp - e.dp) <= 0.15 * max(o.dp, e.dp)]
        for o in reversed(fit):
            open_.remove(o)
            if still_on(df, o, e.t):
                close(o, e)
                break
    for o in open_:
        if fresh(o, now) and still_on(df, o, now):
            close(o, None)
    return pd.DataFrame(rows, columns=RUN_COLS).sort_values("on").reset_index(drop=True)
