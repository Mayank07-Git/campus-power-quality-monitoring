"""Day / range CSV export, German CSV format, translated meter names, theme colours."""
import datetime as dt
import os
import sys

import duckdb
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dashboard"))

import app  # noqa: E402
from data import METERS, DataSource  # noqa: E402


def make_db(tmp_path):
    db = str(tmp_path / "its.duckdb")
    c = duckdb.connect(db)
    c.execute("CREATE TABLE agg (meter_id VARCHAR, rate VARCHAR, ts_utc TIMESTAMP, signal VARCHAR, avg DOUBLE, min DOUBLE, max DOUBLE)")
    c.execute("CREATE TABLE raw (meter_id VARCHAR, plan VARCHAR, ts_utc TIMESTAMP, signal VARCHAR, value DOUBLE)")
    t0 = pd.Timestamp("2026-12-09 23:00")                     # = 10.12.2026 00:00 local (CET)
    rows = []
    for m in METERS:
        for i in range(24 * 60):
            t = t0 + pd.Timedelta(minutes=i)
            rows.append((m, "1min", t, "p_total_w", 6000.0, 6000.0, 6000.0))
            rows.append((m, "1min", t, "u_l1n_v", 230.5, 230.5, 230.5))
    c.executemany("INSERT INTO agg VALUES (?,?,?,?,?,?,?)", rows)
    c.executemany("INSERT INTO raw VALUES (?,?,?,?,?)", [("R3105", "fast", t0 + pd.Timedelta(seconds=i), "p_l1_w", 1000.0 + i)
                                                         for i in range(10)])
    c.close()
    return DataSource(db)


def test_day_export_covers_the_local_day(tmp_path):
    ds = make_db(tmp_path)
    df = app.export_frame(ds, dt.date(2026, 12, 10), dt.date(2026, 12, 10), list(METERS), "1min")
    assert len(df) == 24 * 60 * len(METERS)
    assert df["ts_local"].iloc[0] == "2026-12-10 00:00:00" and df["ts_utc"].iloc[0] == "2026-12-09T23:00:00Z"
    assert {"p_total_w", "u_l1n_v", "meter_id"} <= set(df.columns)


def test_hourly_energy_and_one_second_export(tmp_path):
    ds = make_db(tmp_path)
    h = app.export_frame(ds, dt.date(2026, 12, 10), dt.date(2026, 12, 10), ["R3105"], "1h")
    assert len(h) == 24 and abs(h["energy_kwh"].iloc[0] - 6.0) < 1e-9          # 6 kW for one hour
    s = app.export_frame(ds, dt.date(2026, 12, 10), dt.date(2026, 12, 10), ["R3105"], "1s")
    assert len(s) == 10 and list(s.columns[:3]) == ["ts_local", "ts_utc", "meter_id"]


def test_german_csv_uses_semicolon_and_decimal_comma():
    df = pd.DataFrame({"ts_local": ["2026-12-10 00:00:00"], "u_l1n_v": [230.5]})
    de = app.csv_text(df, "de")
    assert de.startswith("\ufeff") and "ts_local;u_l1n_v" in de and "230,5" in de
    assert "230.5" in app.csv_text(df, "std")


def test_meter_names_follow_the_language():
    names = {"R2115": "Messung Einspeisung", "R2239": "Einspeisung"}
    assert app.meter_name(names, "R2115", "en") == "Incoming supply (measurement)"
    assert app.meter_name(names, "R2239", "en") == "Incoming supply"
    assert app.meter_name(names, "R2239", "de") == "Einspeisung"


def test_chart_colours_follow_the_theme():
    app.set_theme("dark")
    assert app.pal()["today"] != app.PAL["light"]["today"]
    f = app.fig_base()
    assert f.layout.font.color == app.PAL["dark"]["ink2"]
    app.set_theme("light")
    assert app.pal() == app.PAL["light"]


def test_power_factor_is_p_over_s():
    assert abs(app.power_factor(500.0, 1000.0) - 0.5) < 1e-12
    assert abs(app.power_factor(-500.0, 1000.0) - 0.5) < 1e-12          # sign of P (import/export) does not matter
    assert app.power_factor(500.0, None) is None and app.power_factor(500.0, 0.0) is None


def test_event_logs_audit_and_alarm_changes(tmp_path, monkeypatch):
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "dashboard"))
    import eventlog
    monkeypatch.setenv("ITS_STATE_DIR", str(tmp_path / "s"))
    assert eventlog.read("audit").empty
    eventlog.append("audit", user="anna", role="team", event="login", ip="1.2.3.4")
    eventlog.append("alarms", meter="R3105", **{"from": "normal", "to": "notice"}, signals="thd_i_l2_pct")
    a = eventlog.read("audit")
    assert list(a["user"]) == ["anna"] and a["event"].iloc[0] == "login"
    assert eventlog.last_levels() == {"R3105": "notice"}


def test_harmonic_summary_in_amps_and_neutral_note():
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "dashboard"))
    import pandas as pd
    import app
    rows = []
    for p, f in (("l1", 2.5), ("l2", 1.7), ("l3", 0.9), ("n", 0.3)):
        for o, a in ((1, f), (3, 0.7), (5, 0.6), (9, 0.5)):
            rows.append(("i", p, o, a if p != "n" or o != 3 else 1.7))
    h = pd.DataFrame(rows, columns=["kind", "phase", "order", "avg"])
    txt = str(app.harmonic_summary(h, "en"))
    assert "Harmonic current in numbers" in txt and "3. · 1.70 A" in txt     # largest in N = 3rd
    assert "neutral carries" in txt                                         # triplens add up in N
    assert str(app.harmonic_summary(h.iloc[0:0], "en")) == str(app.html.Div())
