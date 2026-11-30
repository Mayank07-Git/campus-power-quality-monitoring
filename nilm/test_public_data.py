"""Tests for nilm/public_data.py (PLAID and BLOND). Run: python -m pytest nilm

The test files are built exactly like the published ones: PLAID csv = current, voltage at 30 kHz
(github.com/jingkungao/PLAID), BLOND summary = the datasets written by one_second_data_summary.py
(github.com/kriechi/building-level-office-environment-dataset). No network is used.
"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import h5py
import numpy as np
import pandas as pd
import pytest

import sys
sys.path.insert(0, str(Path(__file__).parent))
import public_data as pdx  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RULES = pdx.load_type_rules(Path(__file__).with_name("load_types.csv"))
FS = 30000


def wave(seconds=3.0, f0=50.0, v_rms=230.0, fs=FS):
    t = np.arange(int(seconds * fs)) / fs
    return t, np.sqrt(2) * v_rms * np.sin(2 * np.pi * f0 * t)


def heater(seconds=3.0, f0=50.0, v_rms=230.0, watts=2000.0):
    t, v = wave(seconds, f0, v_rms)
    return v / (v_rms ** 2 / watts), v


def pulses(seconds=3.0, f0=50.0, v_rms=230.0):
    """Electronic power supply: current only near the voltage peaks."""
    t, v = wave(seconds, f0, v_rms)
    s = np.sin(2 * np.pi * f0 * t)
    return 2.0 * np.clip(np.abs(s) - 0.85, 0, None) / 0.15 * np.sign(s), v


# ---------------------------------------------------------------- features

def test_resistive_load_gives_power_factor_one_and_no_harmonics():
    i, v = heater()
    f = pdx.waveform_features(i, v, FS)
    assert f["steady_ok"]
    assert f["mains_hz"] == pytest.approx(50, abs=0.01)
    assert f["p_w"] == pytest.approx(2000, rel=0.005)
    assert f["pf"] > 0.999 and f["thd_i_pct"] < 1 and abs(f["q_var"]) < 10


def test_lagging_current_gives_positive_reactive_power():
    t, v = wave()
    i = np.sqrt(2) * 5 * np.sin(2 * np.pi * 50 * t - np.pi / 6)        # 5 A, 30 degrees behind
    f = pdx.waveform_features(i, v, FS)
    assert f["pf"] == pytest.approx(np.cos(np.pi / 6), abs=0.005)
    assert f["q_var"] == pytest.approx(230 * 5 * 0.5, rel=0.01)


def test_electronic_load_has_strong_third_harmonic():
    i, v = pulses()
    f = pdx.waveform_features(i, v, FS)
    assert f["thd_i_pct"] > 60 and f["h3_pct"] > 50 and f["pf"] < 0.8


def test_start_up_peak_and_settling_time_at_60_hz():
    i, v = heater(seconds=2.0, f0=60.0, v_rms=120.0, watts=1000.0)
    n = int(0.3 * FS)
    i[:n] *= 5                                                         # motor-like start: 5 x for 0.3 s
    f = pdx.waveform_features(i, v, FS)
    assert f["mains_hz"] == pytest.approx(60, abs=0.01)
    assert f["inrush_ratio"] == pytest.approx(5, rel=0.05)
    assert f["settle_s"] == pytest.approx(0.3, abs=0.02)


def test_device_off_at_the_end_is_flagged():
    i, v = heater(seconds=1.0)
    i[int(0.5 * FS):] = 0
    assert pdx.waveform_features(i, v, FS)["steady_ok"] is False


@pytest.mark.parametrize("name,expected", [
    ("Heater", "resistive"), ("Hairdryer", "resistive"), ("hair dryer", "resistive"),
    ("Fan heater", "resistive"), ("Soldering Iron", "resistive"), ("Incandescent Light Bulb", "resistive"),
    ("Compact Fluorescent Lamp", "electronic"), ("fluorescent tube", "ballast"), ("Laptop charger", "electronic"),
    ("PC", "electronic"), ("Fan", "motor"), ("Screen Motor", "motor"), ("Microwave", "other"), ("Desk Lamp", "other"),
])
def test_load_types(name, expected):
    assert pdx.load_type(name, RULES) == expected


# ---------------------------------------------------------------- PLAID end to end

def csv_bytes(i, v, header=False):
    buf = io.StringIO()
    if header:
        buf.write("current,voltage\n")
    np.savetxt(buf, np.column_stack([i, v]), delimiter=",", fmt="%.3f")
    return buf.getvalue().encode()


def make_plaid(folder: Path, layout: str):
    t, v = wave(2.0, 60.0, 120.0)
    rec = {"1": heater(2.0, 60.0, 120.0, 1500.0), "2": (np.sqrt(2) * 0.5 * np.sin(2 * np.pi * 60 * t - 0.6), v),
           "3": pulses(2.0, 60.0, 120.0)}
    types = {"1": "Heater", "2": "Fan", "3": "Laptop"}
    with zipfile.ZipFile(folder / "submetered.zip", "w", zipfile.ZIP_DEFLATED) as zf:
        for k, (i, vv) in rec.items():
            zf.writestr(f"submetered/{k}.csv", csv_bytes(i, vv, header=(k == "2")))
    inner = {k: {"appliance": {"brand": "", "type": types[k]} if layout == "2018" else {"brand": ""},
                 "header": {"sampling_frequency": "30000Hz"}, "location": f"house{k}",
                 "instances": {"status": "off-on"}} for k in rec}
    if layout == "2014":                                   # the old layout has "type" at the top
        for k in inner:
            inner[k]["type"] = types[k]
        meta = [{"id": k, "meta": m} for k, m in inner.items()]
    else:
        meta = {f"{k}.csv": m for k, m in inner.items()}
    (folder / "metadata_submetered.json").write_text(json.dumps(meta))


@pytest.mark.parametrize("layout", ["2014", "2018"])
def test_plaid_features_for_both_metadata_layouts(tmp_path, layout):
    make_plaid(tmp_path, layout)
    df = pdx.plaid_features(tmp_path / "metadata_submetered.json", tmp_path / "submetered.zip",
                            tmp_path / "out.csv", RULES)
    assert list(df["appliance_type"]) == ["Heater", "Fan", "Laptop"]
    assert list(df["load_type"]) == ["resistive", "motor", "electronic"]
    assert df.loc[0, "p_w"] == pytest.approx(1500, rel=0.01)
    assert df.loc[1, "q_var"] > 0 and df.loc[2, "h3_pct"] > 50
    assert list(df["location"]) == ["house1", "house2", "house3"]
    assert (tmp_path / "out.csv").exists()


def test_plaid_type_filter(tmp_path):
    make_plaid(tmp_path, "2018")
    df = pdx.plaid_features(tmp_path / "metadata_submetered.json", tmp_path / "submetered.zip",
                            tmp_path / "out.csv", RULES, types={"heater"})
    assert list(df["appliance_type"]) == ["Heater"]


# ---------------------------------------------------------------- BLOND end to end

def write_summary(path: Path, day: tuple, name: str, values: dict, delay=36000):
    """Same layout as make_hdf5_file() in one_second_data_summary_functions.py."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(path, "w") as f:
        f.attrs.create("year", day[0], dtype="uint32")
        f.attrs.create("month", day[1], dtype="uint32")
        f.attrs.create("day", day[2], dtype="uint32")
        f.attrs.create("name", bytes(name, "ASCII"))
        f.attrs.create("frequency", 6400, dtype="uint64")
        f.attrs.create("average_frequency", 6399.9, dtype="float")
        f.attrs.create("delay_after_midnight", delay, dtype="int32")
        for k in sorted(values):
            f.create_dataset(k, data=values[k].astype("f"), dtype="f", compression="gzip", shuffle=True)


def medal_values(n=3600):
    v = np.full(n, 231.0)
    v[3000:3010] = 0                                       # missing raw file: zeros in the summary
    p = {s: np.zeros(n) for s in range(1, 7)}
    p[1][600:900] = 2000                                   # kettle on twice
    p[1][1800:2000] = 1990
    p[2][:] = 45                                           # laptop / later monitor in socket 2
    vals = {"voltage_rms": v, "mains_frequency": np.full(n, 50.0)}
    for s in range(1, 7):
        vals[f"real_power{s}"] = p[s]
        vals[f"apparent_power{s}"] = p[s] / (0.99 if s == 1 else 0.6)
        vals[f"power_factor{s}"] = np.where(p[s] > 0, 0.99 if s == 1 else 0.6, 0)
        vals[f"current_rms{s}"] = vals[f"apparent_power{s}"] / v.clip(1)
    return vals


def appliance_log():
    kettle = {"class_name": "Kettle", "appliance_name": "Kettle-1", "power": 2000}
    empty = {"class_name": None, "appliance_name": None, "power": None}
    first = {"timestamp": "2017-03-20T09-00-00", "socket_1": kettle,
             "socket_2": {"class_name": "Laptop", "appliance_name": "Laptop-3", "power": 60}}
    second = {"timestamp": "2017-03-20T10-30-00", "socket_1": kettle,
              "socket_2": {"class_name": "Monitor", "appliance_name": "Monitor-1", "power": 30}}
    for e in (first, second):
        for s in range(3, 7):
            e[f"socket_{s}"] = empty
    return {"MEDAL-6": {"circuit_id": "L2", "entries": [first, second]}}


def test_blond_summary_to_labelled_one_second_data(tmp_path):
    src = tmp_path / "blond"
    write_summary(src / "BLOND-50/2017-03-20/medal-6/summary-2017-03-20-medal-6.hdf5", (2017, 3, 20), "medal-6",
                  medal_values())
    clear = {f"{q}{ph}": np.full(3600, 230.0 if q == "voltage_rms" else 900.0) for ph in (1, 2, 3)
             for q in ("voltage_rms", "current_rms", "real_power", "apparent_power", "power_factor")}
    clear["mains_frequency"] = np.full(3600, 50.0)
    write_summary(src / "BLOND-50/2017-03-20/clear/summary-2017-03-20-clear.hdf5", (2017, 3, 20), "clear", clear)
    (src / "appliance_log.json").write_text(json.dumps(appliance_log()))

    agg = pdx.blond_convert(src, tmp_path / "out", tmp_path / "appliances.csv", RULES)
    long = pd.read_parquet(tmp_path / "out/date=2017-03-20/medal-6.parquet")
    assert len(long) == 3600 * 6
    assert str(long["ts"].dt.tz) == "UTC" and long["ts"].min() == pd.Timestamp("2017-03-20 09:00", tz="UTC")
    s2 = long[long.socket == 2].sort_values("ts")
    assert s2["class_name"].iloc[0] == "Laptop" and s2["class_name"].iloc[-1] == "Monitor"   # 10:30 change
    assert s2["load_type"].iloc[0] == "electronic"
    assert long[(long.socket == 1)]["p_w"].isna().sum() == 10                                # missing seconds
    kettle = agg[agg.class_name == "Kettle"].iloc[0]
    assert kettle["switch_ons"] == 2 and kettle["load_type"] == "resistive"
    assert kettle["median_p_on_w"] == pytest.approx(2000, abs=15)
    assert kettle["median_pf_on"] == pytest.approx(0.99, abs=0.001)
    assert set(agg["class_name"]) == {"Kettle", "Laptop", "Monitor"}                         # empty sockets dropped
    wide = pd.read_parquet(tmp_path / "out/date=2017-03-20/clear.parquet")
    assert {"real_power1", "voltage_rms3", "f_hz"} <= set(wide.columns) and len(wide) == 3600


@pytest.mark.parametrize("day,rows", [((2017, 3, 26), 23 * 3600), ((2016, 10, 30), 25 * 3600)])
def test_clock_change_days_stay_correct(day, rows):
    local, utc = pdx.summary_times({"year": day[0], "month": day[1], "day": day[2], "delay_after_midnight": 0}, rows)
    assert local[-1] == pd.Timestamp(*day, 23, 59, 59)
    assert utc.is_monotonic_increasing and not utc.isna().any()


def test_rsync_rules_take_summaries_only():
    import datetime as dt
    rules = pdx.blond_rsync_filters(pdx.parse_days("2017-03-20:2017-03-21"))
    assert "--include=/BLOND-50/2017-03-21/medal-*/summary-2017-03-21-medal-*.hdf5" in rules
    assert "--include=/BLOND-50/2017-03-20/clear/summary-2017-03-20-clear.hdf5" in rules
    assert rules[-1] == "--exclude=*"
    assert all("summary-" in r for r in rules if r.endswith(".hdf5"))          # never the raw files
    assert pdx.parse_days("2017-03-20") == [dt.date(2017, 3, 20)]


def test_figshare_file_list():
    article = {"files": [{"name": "submetered.zip", "size": 10, "download_url": "u1"},
                         {"name": "metadata_submetered.json", "size": 2, "download_url": "u2"},
                         {"name": "aggregated.zip", "size": 9, "download_url": "u3"}]}
    found, missing = pdx.figshare_files(article)
    assert [f["download_url"] for f in found] == ["u2", "u1"] and not missing
    assert pdx.figshare_files({"files": []})[1] == list(pdx.PLAID_FILES)


def test_inspect_shows_what_is_inside(tmp_path):
    make_plaid(tmp_path, "2018")
    write_summary(tmp_path / "summary-2017-03-20-medal-6.hdf5", (2017, 3, 20), "medal-6", medal_values(60))
    out = io.StringIO()
    for p in ("metadata_submetered.json", "submetered.zip", "summary-2017-03-20-medal-6.hdf5", "."):
        pdx.inspect(tmp_path / p, out=out)
    text = out.getvalue()
    assert "real_power1" in text and "submetered/1.csv" in text and "dict with 3 keys" in text
