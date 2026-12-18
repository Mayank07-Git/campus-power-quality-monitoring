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
    assert one["level"] == "notice" and "cause_check_meas:L2" in one["causes"]


def hourly(days=40):
    rows = []
    for k in range(1, days + 1):
        d = DAY - dt.timedelta(days=k)
        for h in range(24):
            kwh = (20 if 8 <= h < 18 else 6) if al.day_type(d) == "work" else 5
            rows.append((d, h, kwh + 0.1 * k))
    return pd.DataFrame(rows, columns=["date", "hour", "kwh"])


def test_forecast_baselines_learn_from_history():
    wide = fc.hourly_table(hourly())
    a = fc.baseline_a(wide, DAY)
    mean, std, n = fc.baseline_b(wide, DAY)
    assert a is not None and abs(a[12] - 20.7) < 1e-9                  # same weekday last week, 12:00
    assert n == al.HISTORY_DAYS and 20 < mean[12] < 22 and 5 < mean[3] < 8
    bt = fc.backtest(wide)
    assert len(bt) == 7 and bt["b_err_pct"].abs().max() < 25          # the test data has a trend of 2.4 kWh per day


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
