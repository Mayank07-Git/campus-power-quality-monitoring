"""Breathing band, 15-minute rule, decision matrix, likely cause, and the forecast baselines."""
import datetime as dt
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dashboard"))

import alerts as al  # noqa: E402
import forecast as fc  # noqa: E402

DAY = dt.date(2027, 1, 13)            # a Wednesday after the Christmas break


def history(days=40, base=1000.0, noise=50.0, meter="R2239", signal="p_l2_w", seed=1):
    """10-min values for past days: night `base`, day 3 x base, with noise."""
    rng = np.random.default_rng(seed)
    rows = []
    for k in range(1, days + 1):
        d = DAY - dt.timedelta(days=k)
        for slot in range(144):
            t = dt.datetime.combine(d, dt.time(0)) + dt.timedelta(minutes=10 * slot)
            level = base * (3 if 8 <= t.hour < 18 and al.day_type(d) == "work" else 1)
            rows.append((meter, signal, t, level + rng.normal(0, noise)))
    return pd.DataFrame(rows, columns=["meter_id", "signal", "t", "avg"])


def today_minutes(values, meter="R2239", signal="p_l2_w", start="21:00"):
    t0 = dt.datetime.combine(DAY, dt.time.fromisoformat(start))
    return pd.DataFrame([(meter, signal, t0 + dt.timedelta(minutes=i), v) for i, v in enumerate(values)],
                        columns=["meter_id", "signal", "t", "avg"])


def test_day_types_and_comparable_days():
    assert al.day_type(dt.date(2027, 1, 13)) == "work"
    assert al.day_type(dt.date(2027, 1, 16)) == "off"                 # Saturday
    assert al.day_type(dt.date(2026, 12, 28)) == "off"                # Christmas break counts as a holiday
    days = [DAY - dt.timedelta(days=k) for k in range(1, 40)]
    comp = al.comparable_days(days, DAY)
    assert len(comp) == al.HISTORY_DAYS and all(al.day_type(d) == "work" for d in comp) and comp[0] < DAY


def test_band_breathes_with_the_time_of_day():
    b = al.bands(history(), DAY)
    night = b[b.slot == 2 * 6].iloc[0]                                  # 02:00
    noon = b[b.slot == 12 * 6].iloc[0]                                  # 12:00
    assert abs(night["mean"] - 1000) < 60 and abs(noon["mean"] - 3000) < 60
    assert night["n_days"] >= al.HISTORY_DAYS - 1                      # at most one noisy day left out
    assert night["lo"] < 1000 < night["hi"] and noon["lo"] < 3000 < noon["hi"]


def test_an_earlier_fault_does_not_widen_the_band():
    h = history(noise=20.0)
    bad_day = sorted({t.date() for t in h.t if al.day_type(t.date()) == "work"})[-1]
    h.loc[(h.t.dt.date == bad_day) & (h.t.dt.hour == 2), "avg"] = 9000   # one night with a fault
    b = al.bands(h, DAY)
    assert b[b.slot == 12]["hi"].iloc[0] < 1500                        # 02:00 band stays near the normal 1000 W


def test_fifteen_minutes_outside_counts_fourteen_do_not():
    b = al.bands(history(), DAY)
    assert al.deviations(today_minutes([1000] * 30 + [2800] * 14), b).empty
    d = al.deviations(today_minutes([1000] * 30 + [2800] * 15), b)
    assert len(d) == 1 and d.iloc[0]["direction"] == "up" and d.iloc[0]["minutes"] == 15


def test_too_few_comparable_days_means_learning():
    b = al.bands(history(days=4), DAY)
    assert (b["n_days"] < al.MIN_DAYS).all()
    assert al.deviations(today_minutes([5000] * 30), b).empty


def test_decision_matrix_and_likely_cause():
    now = dt.datetime.combine(DAY, dt.time(22, 0))
    devs = pd.DataFrame([("R2239", "p_l2_w", now, 20, 2800.0, 1000.0, 800.0, 1200.0, "up"),
                         ("R2239", "i_l2_a", now, 20, 12.0, 4.3, 3.0, 5.6, "up")],
                        columns=["meter_id", "signal", "since", "minutes", "value", "expected", "lo", "hi", "direction"])
    st = al.meter_status(["R2239", "R3105", "R3214", "R2115"], devs, {"R3105": ["hard_nodata"]}, {"R2115"}, now)
    assert st["R2239"]["level"] == "warning" and "cause_left_on:L2" in st["R2239"]["causes"]
    assert st["R3105"]["level"] == "alarm"
    assert st["R2115"]["level"] == "learning" and st["R3214"]["level"] == "normal"
    one = al.meter_status(["R2239"], devs.iloc[[1]], {}, set(), now)["R2239"]
    assert one["level"] == "notice" and one["causes"] == []          # one signal alone: no guessed cause
    opp = devs.copy()
    opp.loc[1, "direction"] = "down"                                     # P up while I down: physically odd
    assert "cause_check_meas:L2" in al.meter_status(["R2239"], opp, {}, set(), now)["R2239"]["causes"]


def test_only_meaningful_directions_count():
    assert al.counts("i_l1_a", "up", 4.0, 3.0) and not al.counts("i_l1_a", "down", 0.9, 1.2)
    assert not al.counts("thd_i_l1_pct", "down", 42.0, 47.6)            # less distortion is never a fault
    assert not al.counts("p_l1_w", "down", 400.0, 500.0) and al.counts("p_l1_w", "down", 200.0, 500.0)


def test_deviation_started_before_midnight_keeps_real_start():
    b = al.bands(history(), DAY)
    prev = b.assign(slot=b["slot"] - 24 * 60 // al.SLOT_MIN)             # same band used for yesterday's last hour
    mid = dt.datetime.combine(DAY, dt.time(0))
    t = [mid - dt.timedelta(minutes=30) + dt.timedelta(minutes=k) for k in range(40)]
    today = pd.DataFrame({"meter_id": "R2239", "signal": "p_l2_w", "t": t, "avg": 5000.0})
    d = al.deviations(today, pd.concat([prev, b]), day=DAY)
    assert len(d) == 1 and d["since"].iloc[0] == t[0] and d["minutes"].iloc[0] == 40


def hourly(days=40, trend=0.1):
    rows = []
    for k in range(1, days + 1):
        d = DAY - dt.timedelta(days=k)
        for h in range(24):
            kwh = (20 if 8 <= h < 18 else 6) if al.day_type(d) == "work" else 5
            rows.append((d, h, kwh + trend * k))
    return pd.DataFrame(rows, columns=["date", "hour", "kwh"])


def test_forecast_baselines_learn_from_history():
    wide = fc.hourly_table(hourly())
    a = fc.baseline_a(wide, DAY)
    mean, std, n = fc.baseline_b(wide, DAY)
    assert fc.day_a(wide, DAY) == dt.date(2026, 12, 16)                # 6 Jan is a block week, 23 and 30 Dec too quiet
    assert a is not None and abs(a[12] - wide.loc[dt.date(2026, 12, 16), 12]) < 1e-9
    used, k = fc.days_b(wide, DAY)
    assert n == al.HISTORY_DAYS and k == "lecture" and used[:3] == [dt.date(2027, 1, 12), dt.date(2027, 1, 11), dt.date(2026, 12, 18)]
    assert abs(mean[12] - wide.loc[used, 12].mean()) < 1e-9
    bt = fc.backtest(fc.hourly_table(hourly(trend=0.0)))
    assert len(bt) == 7 and bt["b_err_pct"].abs().max() < 1e-6        # the same every day: the forecast must be exact


def test_thd_at_low_current_does_not_count():
    now = dt.datetime.combine(DAY, dt.time(15, 0))
    devs = pd.DataFrame([("R3105", "thd_i_l2_pct", now, 20, 65.0, 23.0, 0.0, 40.0, "up"),
                         ("R3105", "p_l1_w", now, 20, 3000.0, 1000.0, 800.0, 1200.0, "up")],
                        columns=["meter_id", "signal", "since", "minutes", "value", "expected", "lo", "hi", "direction"])
    today = pd.DataFrame([("R3105", "i_l2_a", now, 1.2), ("R3105", "i_l1_a", now, 13.0)], columns=["meter_id", "signal", "t", "avg"])
    left = al.drop_low_current_thd(devs, today)
    assert list(left["signal"]) == ["p_l1_w"]                               # THD-I L2 at 1.2 A dropped
    today.loc[0, "avg"] = 5.0
    assert len(al.drop_low_current_thd(devs, today)) == 2                    # at 5 A it counts


def test_acknowledge_shelve_undo_and_worse_level(tmp_path, monkeypatch):
    import os, sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "dashboard"))
    import eventlog, app
    monkeypatch.setenv("ITS_STATE_DIR", str(tmp_path / "s"))
    now = pd.Timestamp.now().floor("s")
    ts = lambda m: f"{now - pd.Timedelta(minutes=m):%Y-%m-%d %H:%M:%S}"
    eventlog.append("alarms", t=ts(60), meter="R3236", **{"from": "normal", "to": "notice"})
    assert app.ack_state("R3236", "notice") is None
    eventlog.append("acks", t=ts(50), meter="R3236", action="ack", level="notice", reason="checked_ok", user="thomas")
    st = app.ack_state("R3236", "notice")
    assert st["kind"] == "ack" and st["user"] == "thomas"
    assert app.ack_state("R3236", "warning") is None                     # got worse: needs a new acknowledgement
    assert app.ack_state("R3236", "normal") is None
    eventlog.append("acks", t=ts(40), meter="R3236", action="undo", reason="undo", user="thomas")
    assert app.ack_state("R3236", "notice") is None
    eventlog.append("acks", t=ts(30), meter="R3236", action="shelve", reason="shelved", user="thomas",
                    until=f"{now + pd.Timedelta(hours=4):%Y-%m-%d %H:%M:%S}")
    assert app.ack_state("R3236", "warning")["kind"] == "shelve"
    eventlog.append("alarms", t=ts(20), meter="R3236", **{"from": "notice", "to": "normal"})
    eventlog.append("alarms", t=ts(10), meter="R3236", **{"from": "normal", "to": "notice"})
    eventlog.append("acks", t=ts(5), meter="R3236", action="undo", reason="undo", user="thomas")
    assert app.ack_state("R3236", "notice") is None                     # new episode, nothing acknowledged
    rep = app.alarm_frame("en", 1)
    assert "Acknowledged" in rep.columns and rep["Response time"].str.contains("min").any()


def test_status_page_has_one_row_per_meter_with_readings(monkeypatch):
    import app
    devs = pd.DataFrame([dict(meter_id="R3236", signal="thd_i_l3_pct", direction="up", since=pd.Timestamp("2026-12-24 21:00"), minutes=95,
                              value=42.0, expected=35.3, lo=30.0, hi=40.0)])
    ok = dict(level="normal", hard=[], devs=devs.iloc[:0], causes=[])
    st = dict(computed=pd.Timestamp("2026-12-24 22:34"), devs=devs,
              status={m: ok for m in app.METERS} | {"R3236": dict(ok, level="notice", devs=devs)})

    class DS:
        def alert_state(self, wait=0): return st
        def latest_minute(self): return pd.DataFrame({"p_total_w": [1040.0]}, index=["R3236"])
        def last_seen(self): return pd.DataFrame({"t": [pd.Timestamp.now(tz=app.TZ)]}, index=["R3236"])
        def meter_names(self): return {}

    monkeypatch.setattr(app.auth, "current", lambda: {"user": "x", "role": "viewer"})
    rows = app.alert_panel(DS(), "en", live=True)
    txt = [str(r) for r in rows]
    assert "R3236" in txt[0] and "42.0 %" in txt[0] and "30.0 % – 40.0 %" in txt[0] and "1.04" in txt[0]      # needs attention: first
    assert sum("live-grid" in x for x in txt) == len(app.METERS)
    assert not any("live-grid" in str(r) for r in app.alert_panel(DS(), "en"))                                # Overview stays short
    st = app.PENDING
    assert sum("live-grid" in str(r) for r in app.alert_panel(DS(), "en", live=True)) == len(app.METERS)      # readings do not wait


def test_calendar_kinds():
    from campus_calendar import kind
    K = {(2026, 12, 18): "lecture", (2026, 12, 20): "off", (2026, 12, 22): "quiet", (2026, 12, 24): "closed", (2026, 12, 27): "closed",
         (2027, 1, 2): "off", (2027, 1, 5): "quiet", (2027, 1, 11): "lecture", (2027, 2, 3): "exam", (2027, 2, 6): "off",
         (2027, 3, 1): "quiet", (2027, 3, 26): "closed"}
    assert {k: kind(dt.date(*k)) for k in K} == K


def test_forecast_compares_only_days_of_the_same_kind():
    """Daily energy as measured on the Pi, 17 to 23 Dec 2026, spread evenly over the day."""
    kwh = {17: 399, 18: 290, 19: 166, 20: 117, 21: 254, 22: 240, 23: 198, 24: 103}
    lect = {dt.date(2026, 12, d): v for d, v in {9: 391, 10: 377, 11: 287, 14: 423, 15: 409, 16: 391}.items()}
    days = lect | {dt.date(2026, 12, d): v for d, v in kwh.items()}
    wide = pd.DataFrame({h: {d: v / 24 for d, v in days.items()} for h in range(24)}).sort_index()
    D = lambda d: dt.date(2026, 12, d)
    assert fc.days_b(wide, D(21))[1] == "lecture"                        # first quiet day: nothing better known
    assert fc.days_b(wide, D(22)) == ([D(21)], "quiet")
    assert abs(fc.baseline_b(wide, D(23))[0].sum() - 247) < 0.01          # was 356 kWh before, 198 were used
    assert fc.baseline_a(wide, D(25)) is None                             # no longer a copy of Friday, a lecture day
    assert abs(fc.baseline_b(wide, D(25))[0].sum() - 103) < 0.01
    assert fc.baseline_a(wide, D(18)).sum() - 287 < 0.01
