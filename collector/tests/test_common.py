import configparser
import csv
import os
import sqlite3
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]

import check_map                    # noqa: E402
import collector                    # noqa: E402
import extract                      # noqa: E402
import janitza_map as jm            # noqa: E402
from fake_meter import FakeMeter, write_map   # noqa: E402


@pytest.fixture
def setup(tmp_path):
    meter = FakeMeter()
    (tmp_path / "meters.csv").write_text(
        "id,janitza_name,host,port,unit_id,enabled\nR3105,UMG 3.105,127.0.0.1,%d,1,1\n" % meter.port)
    write_map(tmp_path / "map.csv")
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(os.path.join(ROOT, "collector.ini"), encoding="utf-8")
    cfg["collector"]["map_file"] = str(tmp_path / "map.csv")
    cfg["collector"]["equivalents_file"] = str(tmp_path / "maps" / "core_equivalents.csv")
    cfg["collector"]["min_free_gb"] = "0"
    cfg["core"]["file"] = os.path.join(ROOT, "core_signals.csv")
    cfg["harmonics"]["interval_s"] = "2"
    with open(tmp_path / "c.ini", "w") as f:
        cfg.write(f)
    yield tmp_path, meter
    meter.stop()


def run(tmp_path, seconds=4.5, extra=()):
    return collector.main(["--config", str(tmp_path / "c.ini"), "--meters", str(tmp_path / "meters.csv"),
                           "--data", str(tmp_path / "data"), "--test", str(seconds), "--no-upload"] + list(extra))


def test_unreleased_meter_is_refused(tmp_path):
    (tmp_path / "m.csv").write_text("id,janitza_name,host,port,unit_id,enabled\nR2215,UMG 2.215,139.6.51.141,502,1,1\n")
    with pytest.raises(ValueError):
        collector.load_meters(str(tmp_path / "m.csv"))


def test_shipped_meter_list_is_the_five_released():
    ms = collector.load_meters(os.path.join(ROOT, "meters.csv"))
    assert {m["host"] for m in ms} == {"139.6.51.92", "139.6.51.142", "139.6.51.143", "139.6.51.144", "139.6.51.140"}


def test_map_reading_arrays_and_names(tmp_path):
    write_map(tmp_path / "map.csv")
    e = jm.load_map(str(tmp_path / "map.csv"))
    paths = [x["path"] for x in e]
    assert "Device/VirtualMeter/Group1/I1/IHarmonics[39]" in paths
    h = [x for x in e if x["path"].endswith("IHarmonics[1]")][0]
    assert h["addr"] == 19502
    assert jm.short_name("Device/VirtualMeter/Group1/I1/IHarmonics[3]")[0] == "i_l1_h07_a"   # odd orders
    assert jm.short_name("Device/Measurements/UG/U2/ULNHarmonics[4]")[0] == "u_l2n_h05_v"
    assert jm.canonical("h_i_l1_1_avg") == "i_l1_h03_a_avg" and jm.canonical("h_u_l3_0") == "u_l3n_h01_v"
    assert jm.short_name("Device/Measurements/UG/U2/ULNRms")[0] == "u_l2n_v"


def test_core_only_without_list(setup):
    tmp, meter = setup
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(tmp / "c.ini")
    cfg["collector"]["map_file"] = str(tmp / "missing.csv")
    with open(tmp / "c.ini", "w") as f:
        cfg.write(f)
    assert run(tmp, 2.5) == 0
    db = list((tmp / "data").glob("common_*.db"))[0]
    c = sqlite3.connect(db)
    assert {r[0] for r in c.execute("select plan from layouts")} == {"fast"}
    assert c.execute("select count(*) from samples").fetchone()[0] >= 2


def test_full_recording_check_and_extract(setup, capsys):
    tmp, meter = setup
    # 1. check_map pairs core addresses with the Janitza list
    assert check_map.main(["--meter", "R3105", "--config", str(tmp / "c.ini"), "--meters", str(tmp / "meters.csv")]) == 0
    with open(tmp / "maps" / "core_equivalents.csv") as f:
        pairs = {r["path"]: int(r["core_address"]) for r in csv.DictReader(l for l in f if not l.startswith("#"))}
    assert pairs["Device/Measurements/UG/U1/ULNRms"] == 1000
    assert pairs["Device/VirtualMeter/Group1/I1/P"] == 1024
    assert "Device/VirtualMeter/Group1/Q1" not in pairs          # 250 var is not any core value
    # 2. record
    assert run(tmp) == 0
    assert meter.codes == {3}                                      # nothing but read requests
    db = list((tmp / "data").glob("common_*.db"))[0]
    c = sqlite3.connect(db)
    plans = {r[0] for r in c.execute("select plan from layouts")}
    assert plans == {"fast", "slow", "harmonics"}
    fast = [r[0] for r in c.execute("select name from layouts where plan='fast'")]
    assert "u_l1n_v" in fast and "u_l1n_v_map" not in fast      # duplicates of core read only once
    assert "q1_total_var" in fast and "i_n_a_map" in fast         # values only the Janitza list has
    assert len(fast) == len(set(fast))
    assert c.execute("select count(*) from samples where layout like 'fast%'").fetchone()[0] >= 4
    ev = [r[0] for r in c.execute("select event from status")]
    assert "online" in ev and "values_refused" in ev               # D does not exist on the meter
    assert c.execute("select value from info where path='Device/Info/Name'").fetchone()[0] == "UMG 3.105"
    assert c.execute("select count(*) from agg_1min").fetchone()[0] > 30
    wp = c.execute("select value from latest where name='energy_wh'").fetchone()[0]
    assert abs(wp - 123456789.5) / wp < 1e-6                       # double read, float32 storage
    c.close()
    # 3. extract
    out = tmp / "export"
    assert extract.main([str(tmp / "data"), "--meters", "R3105", "--signals", "p_l1_w,thd_i_*", "--rate", "raw", "--out", str(out)]) == 0
    with open(out / "R3105_fast_raw.csv") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) >= 4 and abs(float(rows[0]["p_l1_w"]) - 4537.0) < 0.01 and "thd_i_l1_pct" in rows[0]
    assert extract.main([str(tmp / "data"), "--signals", "u_l1n_v,i_l1_h*", "--rate", "1min", "--stats", "avg,max", "--out", str(out)]) == 0
    with open(out / "R3105_1min.csv") as f:
        row = next(csv.DictReader(f))
    assert abs(float(row["u_l1n_v_avg"]) - 230.1) < 0.01
    assert extract.main([str(tmp / "data"), "--signals", "i_l1_h*", "--rate", "10min", "--out", str(out)]) == 0
    with open(out / "R3105_10min.csv") as f:
        row = next(csv.DictReader(f))
    assert abs(float(row["i_l1_h01_a"]) - 20.0) < 0.01
    assert extract.main([str(tmp / "data"), "--list"]) == 0


def test_second_copy_refused(setup):
    import socket
    tmp, _ = setup
    s = socket.socket()
    s.bind(("127.0.0.1", collector.LOCK_PORT))
    try:
        assert run(tmp, 1) == 3
    finally:
        s.close()


def test_offline_meter_is_logged_and_recovers(setup):
    import socket
    tmp, meter = setup
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                  # nothing listens on this port
    (tmp / "meters.csv").write_text("id,janitza_name,host,port,unit_id,enabled\nR3105,UMG 3.105,127.0.0.1,%d,1,1\n" % port)
    assert run(tmp, 2) == 0
    db = list((tmp / "data").glob("common_*.db"))[0]
    c = sqlite3.connect(db)
    assert "offline" in [r[0] for r in c.execute("select event from status")]


def test_slow_harmonics_do_not_delay_fast_values(setup):
    tmp, meter = setup
    meter.slow_from = 19500                    # harmonic block takes 2.5 s per request
    assert run(tmp, 6.5) == 0
    c = sqlite3.connect(list((tmp / "data").glob("common_*.db"))[0])
    ts = [r[0] / 1000 for r in c.execute("select ts_ms from samples where layout like 'fast%' order by ts_ms")]
    gaps = [b - a for a, b in zip(ts, ts[1:])]
    assert len(ts) >= 6 and max(gaps) < 1.6
    assert c.execute("select count(*) from samples where layout like 'harmonics%'").fetchone()[0] >= 1
