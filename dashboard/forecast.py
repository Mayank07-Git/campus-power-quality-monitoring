"""Next-day energy forecast from our own past demand. No trained model, no weather yet.

Two baselines, both learned only from past hourly energy. They only use days of the same kind (campus_calendar.py:
lecture day, day without regular lectures, exam day, weekend, building closed):
A  same weekday: tomorrow 10:00 = 10:00 on the latest same weekday of the same kind, at most 4 weeks ago.
B  hour profile: tomorrow 10:00 = mean of 10:00 on the last 10 days of the same kind, with the standard deviation.
A model (LightGBM with calendar and temperature) only counts if it beats both in the backtest.
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

from alerts import HISTORY_DAYS
from campus_calendar import FALLBACK, kind


def hourly_table(hourly: pd.DataFrame) -> pd.DataFrame:
    """hourly: columns date, hour, kwh (one row per local date and hour, all meters summed) -> wide date x hour."""
    if hourly.empty:
        return pd.DataFrame(columns=range(24))
    return hourly.pivot_table(index="date", columns="hour", values="kwh").reindex(columns=range(24))


def complete_days(wide: pd.DataFrame) -> list[dt.date]:
    return [d for d in wide.index if wide.loc[d].notna().sum() >= 23]


MAX_WEEKS = 4         # baseline A looks back at most this far


def day_a(wide: pd.DataFrame, day: dt.date) -> dt.date | None:
    """The day baseline A copies: latest same weekday of the same kind."""
    for w in range(1, MAX_WEEKS + 1):
        prev = day - dt.timedelta(days=7 * w)
        if prev in wide.index and kind(prev) == kind(day) and wide.loc[prev].notna().sum() >= 23:
            return prev
    return None


def baseline_a(wide: pd.DataFrame, day: dt.date) -> pd.Series | None:
    prev = day_a(wide, day)
    return None if prev is None else wide.loc[prev]


def days_b(wide: pd.DataFrame, day: dt.date) -> tuple[list[dt.date], str]:
    """The days baseline B averages, newest first, and their kind. Rare kinds start with a single day;
    without any day of that kind the most similar kind is used (at least 3 days)."""
    past = [d for d in complete_days(wide) if d < day]
    k = kind(day)
    same = sorted((d for d in past if kind(d) == k), reverse=True)[:HISTORY_DAYS]
    if len(same) >= (1 if k in FALLBACK else 3):
        return same, k
    k = FALLBACK.get(k, k)
    same = sorted((d for d in past if kind(d) == k), reverse=True)[:HISTORY_DAYS]
    return (same if len(same) >= 3 else []), k


def baseline_b(wide: pd.DataFrame, day: dt.date) -> tuple[pd.Series, pd.Series, int] | None:
    days, _ = days_b(wide, day)
    if not days:
        return None
    sub = wide.loc[days]
    return sub.mean(), sub.std(ddof=0), len(days)


def backtest(wide: pd.DataFrame, n_days: int = 7) -> pd.DataFrame:
    """Forecast each of the last n complete days with data from before it only; errors per day."""
    rows = []
    for day in complete_days(wide)[-n_days:]:
        actual = wide.loc[day]
        a = baseline_a(wide, day)
        b = baseline_b(wide, day)
        tot = float(actual.sum())
        row = {"date": day, "actual_kwh": tot}
        for name, fc in (("a", a), ("b", None if b is None else b[0])):
            if fc is None:
                row[f"{name}_kwh"] = row[f"{name}_mae"] = row[f"{name}_err_pct"] = np.nan
            else:
                row[f"{name}_kwh"] = float(fc.sum())
                row[f"{name}_mae"] = float((fc - actual).abs().mean())             # kWh per hour
                row[f"{name}_err_pct"] = (float(fc.sum()) - tot) / tot * 100 if tot else np.nan
        rows.append(row)
    return pd.DataFrame(rows)
