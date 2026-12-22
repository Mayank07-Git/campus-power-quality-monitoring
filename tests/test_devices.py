"""NILM page: guessed load types from steps in the 1-s data."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))
import devices as dv  # noqa: E402


def day(loads, seconds=1800, base=500.0):
    """loads: (on, off, {phase: W}, q per W, harmonic share). 1-s data of one meter as a wide table."""
    t = pd.date_range("2026-12-22 10:00", periods=seconds, freq="s")
    rng = np.random.default_rng(0)
    k = np.arange(seconds)
    d = pd.DataFrame(index=t)
    for p in dv.PH:
        w, q, ih = base + rng.normal(0, 3, seconds), np.zeros(seconds), np.zeros(seconds)
        for on, off, ph, qr, hr in loads:
            m = (k >= on) & (k < off)
            w += m * ph.get(p, 0.0)
            q += m * ph.get(p, 0.0) * qr
            ih += m * ph.get(p, 0.0) / 230 * hr
        i1 = w / 230
        d[f"p_{p}_w"], d[f"q_{p}_var"] = w, q
        d[f"i_{p}_a"], d[f"thd_i_{p}_pct"] = np.hypot(i1, ih), ih / i1 * 100
    return d


KETTLE = (300, 330, {"l1": 2000.0}, -0.008, 0.0)
LIGHTS = (600, 900, {"l1": 335.0, "l2": 645.0, "l3": 330.0}, -0.12, 0.03)
PROJ = (1000, 1200, {"l2": 345.0}, -0.116, 0.25)


def run(loads, **kw):
    d = day(loads, **kw)
    return dv.runs(dv.events(d), d.index[-1], dv.prepare(d))


def test_the_three_known_types_with_power_and_time():
    r = run([KETTLE, LIGHTS, PROJ])
    assert list(r["type"]) == ["heater", "lights", "projector"]
    assert list(r["phases"]) == ["L1", "L1+L2+L3", "L2"]
    assert abs(r.w[0] - 2000) < 30 and abs(r.minutes[0] - 0.5) < 0.05 and abs(r.kwh[0] - 2000 / 120 / 1000) < 0.001
    assert r.sure[0] and not r.sure[2]


def test_small_and_strange_loads_are_not_named():
    assert run([(300, 600, {"l1": 120.0}, 0.0, 0.0)]).empty                       # below 200 W
    assert list(run([(300, 600, {"l1": 900.0}, 0.6, 0.0)])["type"]) == ["unknown"]  # inductive: never tested


def test_projector_size_without_harmonics_is_unknown():
    d = day([PROJ]).assign(thd_i_l2_pct=np.nan)
    assert set(dv.events(d)["type"]) == {"unknown"}


def test_open_run_is_on_now_and_missed_off_is_dropped():
    assert run([(1000, 9999, {"l1": 2000.0}, -0.008, 0.0)])["off"].isna().all()
    d = day([(1000, 1400, {"l1": 2000.0}, -0.008, 0.0)])
    ev = dv.events(d)
    assert dv.runs(ev[ev.sign > 0], d.index[-1], dv.prepare(d)).empty              # power went down again: it is off


def test_model_file_and_second_opinion():
    m = dv.load_model()
    assert m is not None and set(m["classes"]) == {"heater", "lights", "projector"}
    e = dv.events(day([KETTLE, LIGHTS, PROJ]))
    assert (e["vote"] >= dv.MIN_VOTE).all()
    f = dict(dp=2000.0, dp_ph={"l1": 2000.0, "l2": 0.0, "l3": 0.0}, n_ph=1, q_ratio=0.9, h_ratio=1.2)
    assert dv.model_guess(m, f)[0] == "unknown"                                     # far from every test: new device
    assert dv.combine(("lights", True), "heater") == ("unknown", False)             # conflict
    assert dv.combine(("unknown", False), "lights") == ("unknown", False)           # the model never names alone
    assert dv.combine(("lights", True), "unknown") == ("lights", False)


def test_works_without_the_model_file(tmp_path):
    assert dv.load_model(str(tmp_path / "none.json")) is None
    assert dv.model_guess(None, dict(dp=2000.0, dp_ph={"l1": 2000.0}, n_ph=1, q_ratio=0, h_ratio=0)) == ("unknown", 0.0)


def test_two_known_loads_switched_together_are_split():
    a = (300, 900, {"l1": 1982.0}, -0.009, 0.0)
    b = (600, 900, {"l1": 342.0, "l2": 648.0, "l3": 333.0}, -0.11, 0.03)
    d = day([a, b])
    e = dv.events(d, "R3105")
    off = e[e.sign < 0]
    assert sorted(off["type"]) == ["heater", "lights"]
    assert sorted(dv.runs(e, d.index[-1], dv.prepare(d))["type"]) == ["heater", "lights"]


def test_repeated_unknown_loads_are_listed():
    d = day([(300 + 200 * i, 360 + 200 * i, {"l3": 900.0}, 0.6, 0.0) for i in range(5)])
    u = dv.repeated_unknown(dv.events(d))
    assert len(u) == 1 and u.iloc[0]["times"] == 10 and abs(u.iloc[0]["w"] - 900) < 20


def test_a_split_step_counts_only_for_short_runs():
    a = (300, 5400, {"l1": 1982.0}, -0.009, 0.0)
    b = (300, 600, {"l1": 342.0, "l2": 648.0, "l3": 333.0}, -0.11, 0.03)
    d = day([a, b], seconds=6000)
    assert "heater" not in list(dv.runs(dv.events(d, "R3105"), d.index[-1], dv.prepare(d))["type"])
