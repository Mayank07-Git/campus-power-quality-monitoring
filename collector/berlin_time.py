"""UTC -> Berlin local time without any time-zone package.

Python on Windows has no time-zone table unless the extra package `tzdata` is installed, so
zoneinfo.ZoneInfo("Europe/Berlin") fails there. This uses the table when it exists, and otherwise
the EU rule: summer time (UTC+2) from the last Sunday of March 01:00 UTC to the last Sunday of
October 01:00 UTC, else UTC+1.
"""
import datetime as dt

try:
    from zoneinfo import ZoneInfo
    _TZ = ZoneInfo("Europe/Berlin")
except Exception:                                   # no tz table (Windows without tzdata)
    _TZ = None


def _last_sunday(year, month):
    d = dt.datetime(year, month + 1, 1) - dt.timedelta(days=1) if month < 12 else dt.datetime(year, 12, 31)
    return d - dt.timedelta(days=(d.weekday() + 1) % 7)


def offset_hours(utc):
    """1 or 2: Berlin's offset from UTC at that moment (utc: aware or naive-UTC datetime)."""
    u = utc.replace(tzinfo=None) if utc.tzinfo is None else utc.astimezone(dt.timezone.utc).replace(tzinfo=None)
    start = _last_sunday(u.year, 3).replace(hour=1)
    end = _last_sunday(u.year, 10).replace(hour=1)
    return 2 if start <= u < end else 1


def to_berlin(utc):
    """aware UTC datetime -> aware Berlin datetime."""
    if _TZ is not None:
        return utc.astimezone(_TZ)
    return utc.astimezone(dt.timezone(dt.timedelta(hours=offset_hours(utc))))


def berlin_str(ts, fmt="%Y-%m-%d %H:%M:%S"):
    """Unix seconds -> Berlin local time as text."""
    return to_berlin(dt.datetime.fromtimestamp(ts, dt.timezone.utc)).strftime(fmt)
