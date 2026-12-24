"""Daily NILM analysis, maintenance status, energy KPIs."""
import datetime as dt
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))
import daily  # noqa: E402
from data import METERS, DataSource  # noqa: E402
from test_devices import KETTLE, day  # noqa: E402

D0 = dt.date(2027, 1, 11)                               # a Monday


def boiler(secs, gap_h=4.0, w=2000.0, meter="R3236"):
    """One heater that runs every gap_h hours; secs: run time of each day."""
    rows = []
    for i, s in enumerate(secs):
        d = D0 + dt.timedelta(days=i)
        for k in range(int(24 / gap_h)):
            on = pd.Timestamp(d) + pd.Timedelta(hours=1 + k * gap_h)
            rows.append(dict(meter=meter, on=on, off=on + pd.Timedelta(seconds=s), phases="L1", type="heater", sure=True, w=w,
                             minutes=s / 60, kwh=w * s / 3.6e6, day=d, cover=1.0))
    return pd.DataFrame(rows)


def one(secs, **kw):
    x = daily.repeating_loads(boiler(secs, **kw))
    assert len(x) == 1
    return x[0]


def test_repeating_load_is_found_and_counted():
    x = one([92, 91, 93, 92, 92, 91, 92])
    assert x["status"] == "normal" and abs(x["gap"] - 4) < 0.01 and x["runs"] == 42 and abs(x["hours"] - 42 * 92 / 3600) < 0.05


def test_slow_change_goes_from_watch_to_check():
    ok = [92, 91, 93, 92, 92, 91]
    assert one(ok + [130])["status"] == "watch"
    assert one(ok + [130, 131])["status"] == "watch"
    assert one(ok + [130, 131, 133])["status"] == "check"
    assert one(ok + [130, 131, 133, 92])["status"] == "normal"      # only days in a row count
    assert one([92, 91, 93, 92])["status"] == "learning"


def test_creeping_change_is_not_hidden_by_the_reference():
    assert one([92 + 2 * i for i in range(20)])["status"] == "check"


def test_missing_load_is_reported():
    r = boiler([92] * 7)
    assert daily.repeating_loads(r, D0 + dt.timedelta(days=12))[0]["status"] == "gone"


def test_random_kettles_at_daytime_are_no_repeating_load():
    r = boiler([92] * 5)
    r["on"] = r["on"].dt.normalize() + pd.Timedelta(hours=11)
    assert daily.repeating_loads(r) == []


def test_night_use_reports_only_a_lasting_rise():
    n = pd.DataFrame({"R2115": [900.0] * 10 + [1500.0] * 3, "R2239": [300.0] * 10 + [100.0] * 3}, index=pd.date_range("2027-01-01", periods=13).date)
    s = {x["meter"]: x["status"] for x in daily.night_use(n)}
    assert s == {"R2115": "check", "R2239": "normal"}


def test_kpis_of_a_known_week():
    t = pd.date_range(pd.Timestamp(D0), periods=7 * 1440, freq="min")
    p = np.where((t.hour >= 8) & (t.hour < 16) & (t.dayofweek < 5), 4000.0, 1000.0)
    m = pd.DataFrame(dict(t=t, meter_id="R2115", p_total_w=p, p_l1_w=p * 0.5, p_l2_w=p * 0.3, p_l3_w=p * 0.2))
    k = daily.energy_kpis(m, D0 + dt.timedelta(days=7)).loc["R2115"]
    assert k["days"] == 7 and abs(k["kwh_work"] - 48) < 0.01 and abs(k["kwh_off"] - 24) < 0.01
    assert k["base_w"] == 1000 and k["peak_kw"] == 4 and k["phase"] == "L1" and abs(k["phase_max"] - 50) < 0.01
    assert abs(k["load_factor"] - (5 * 48 + 2 * 24) / 7 / 24 / 4 * 100) < 0.01


def database(path):
    """Two hours of 1-s data on 22 Dec 2026, last reading on the next day."""
    c = duckdb.connect(str(path))
    c.execute("CREATE TABLE raw (meter_id VARCHAR, plan VARCHAR, ts_utc TIMESTAMP, signal VARCHAR, value DOUBLE)")
    c.execute("CREATE TABLE readings (meter_id VARCHAR, plan VARCHAR, ts_utc TIMESTAMP)")
    c.execute("CREATE TABLE agg (meter_id VARCHAR, rate VARCHAR, ts_utc TIMESTAMP, signal VARCHAR, avg DOUBLE, min DOUBLE, max DOUBLE)")
    x = day([KETTLE]).rename_axis("ts_utc").reset_index().melt("ts_utc", var_name="signal", value_name="value")  # noqa: F841
    c.execute("INSERT INTO raw SELECT 'R3214', 'fast', ts_utc, signal, value FROM x")
    c.execute("INSERT INTO readings VALUES ('R3214', 'fast', TIMESTAMP '2026-12-23 02:00:00')")
    c.close()


def test_a_day_is_analysed_once_and_shown(tmp_path):
    import app
    database(tmp_path / "its.duckdb")
    ds = DataSource(str(tmp_path / "its.duckdb"))
    d = dt.date(2026, 12, 22)
    assert ds.recorded_days() == [d]
    assert daily.update(ds.seconds_of_day, ds.recorded_days(), METERS) == 1
    assert daily.update(ds.seconds_of_day, ds.recorded_days(), METERS) == 0          # nothing left to do
    r = daily.load_day(d)["runs"]
    assert len(r) == 1 and r[0]["on"] == "2026-12-22 11:05:00" and r[0]["type"] == "heater"
    for lang, word in (("en", "Heating device"), ("de", "Heizgerät")):
        assert word in str(app.nilm_day_body("2026-12-22", lang))
        assert "nilm-day" in str(app.page_nilm(ds, lang))


def test_today_is_not_analysed(tmp_path):
    database(tmp_path / "its.duckdb")
    c = duckdb.connect(str(tmp_path / "its.duckdb"))
    c.execute("DELETE FROM readings")
    c.execute("INSERT INTO readings VALUES ('R3214', 'fast', TIMESTAMP '2026-12-22 23:20:00')")      # 00:20 local: last hourly file may be missing
    c.close()
    assert DataSource(str(tmp_path / "its.duckdb")).recorded_days() == []


def test_new_model_means_new_analysis(tmp_path, monkeypatch):
    daily.save(dict(day="2026-12-22", version="old", cover={}, steps={}, runs=[], again=[]))
    assert daily.missing_days([dt.date(2026, 12, 22)]) == [dt.date(2026, 12, 22)]


def test_one_run_against_the_normal_range():
    r = boiler([92, 91, 93, 92, 92, 91])
    loads = daily.repeating_loads(r)
    x = r.iloc[0].copy()
    assert daily.run_in_range(x, loads) == "in"
    x["minutes"] = 150 / 60
    assert daily.run_in_range(x, loads) == "out"
    x["meter"] = "R2115"
    assert daily.run_in_range(x, loads) is None
