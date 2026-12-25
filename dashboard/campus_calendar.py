"""What kind of day is it at Campus Gummersbach? Used by the forecast.

Source: semester plan of the engineering programmes, winter term 2026/27 (version of 14 Sep 2026)
https://www.th-koeln.de/mam/downloads/deutsch/hochschule/fakultaeten/informatik_und_ingenieurwissenschaften/semesterplan_ing_wise_2026-2027.pdf
Add the next term here when its plan is published. Dates outside PERIODS count as normal lecture weeks.
"""
from __future__ import annotations

import datetime as dt

from alerts import HOLIDAYS

SOURCE = ("https://www.th-koeln.de/mam/downloads/deutsch/hochschule/fakultaeten/informatik_und_ingenieurwissenschaften/"
          "semesterplan_ing_wise_2026-2027.pdf")
D = dt.date
# (first day, last day, kind, text key). kind: closed > exam > quiet > lecture
PERIODS = [
    (D(2026, 9, 28), D(2026, 12, 20), "lecture", "cal_lecture"),
    (D(2026, 11, 16), D(2026, 11, 20), "exam", "cal_project"),
    (D(2026, 12, 21), D(2026, 12, 23), "quiet", "cal_block"),
    (D(2026, 12, 24), D(2027, 1, 1), "closed", "cal_closed"),
    (D(2027, 1, 4), D(2027, 1, 8), "quiet", "cal_block"),
    (D(2027, 1, 9), D(2027, 1, 31), "lecture", "cal_lecture"),
    (D(2027, 2, 1), D(2027, 2, 12), "exam", "cal_exam"),
    (D(2027, 2, 13), D(2027, 3, 28), "quiet", "cal_free"),
]
RANK = {"closed": 3, "exam": 2, "quiet": 1, "lecture": 0}
# too few days of the same kind so far -> use the kind that is most similar
FALLBACK = {"closed": "off", "exam": "lecture", "quiet": "lecture"}


def kind(d: dt.date) -> str:
    """'lecture', 'quiet' (weekday without regular lectures), 'exam', 'off' (weekend) or 'closed' (holiday, building closed)."""
    hits = [k for a, b, k, _ in PERIODS if a <= d <= b]
    if "closed" in hits or d in HOLIDAYS:
        return "closed"
    if d.weekday() >= 5:
        return "off"
    return max(hits, key=RANK.get, default="lecture")
