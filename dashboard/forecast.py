"""Next-day energy forecast from historical demand (no weather yet).

Two baselines, both learned only from past hourly energy:
A  same weekday last week: tomorrow 10:00 = the value 7 days earlier at 10:00.
B  hour-of-day profile:     tomorrow 10:00 = mean of 10:00 on the last 10 comparable days
                            (same day type: working day or weekend/holiday), with the standard deviation as uncertainty.
A model (gradient boosting with calendar and temperature) only counts if it beats both in the backtest.
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

from alerts import HISTORY_DAYS, comparable_days


def hourly_table(hourly: pd.DataFrame) -> pd.DataFrame:
    """hourly: columns date, hour, kwh (one row per local date and hour, all meters summed) -> wide date x hour."""
    if hourly.empty:
        return pd.DataFrame(columns=range(24))
    return hourly.pivot_table(index="date", columns="hour", values="kwh").reindex(columns=range(24))


def complete_days(wide: pd.DataFrame) -> list[dt.date]:
    return [d for d in wide.index if wide.loc[d].notna().sum() >= 23]


def baseline_a(wide: pd.DataFrame, day: dt.date) -> pd.Series | None:
    prev = day - dt.timedelta(days=7)
    return wide.loc[prev] if prev in wide.index and wide.loc[prev].notna().sum() >= 23 else None


def baseline_b(wide: pd.DataFrame, day: dt.date) -> tuple[pd.Series, pd.Series, int] | None:
    days = comparable_days(complete_days(wide), day, HISTORY_DAYS)
    if len(days) < 3:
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
