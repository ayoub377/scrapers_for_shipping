"""Timestamp discipline.

Origin Thursday t's news window is [Thu 12:00 UK of t-7, Thu 12:00 UK of t): an article
counts for t only if it was seen strictly BEFORE Drewry's release at 12:00 UK on t. One seen
exactly at 12:00:00 may already cite the new value, so it goes to the next week.
GDELT's DATE is UTC and is when GDELT *saw* the article. 12:00 UK is 12:00 UTC in winter
(GMT) and 11:00 UTC in summer (BST); Europe/London handles the switch.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

UK = ZoneInfo("Europe/London")
THURSDAY = 3


def parse_gdelt_ts(value: int | str) -> datetime:
    return datetime.strptime(str(value), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def _release_at(day: date) -> datetime:
    return datetime.combine(day, time(12, 0), tzinfo=UK)


def release_for(ts_utc: datetime) -> datetime:
    """Thursday 12:00 UK release that `ts_utc` comes strictly before (the window's end)."""
    local = ts_utc.astimezone(UK)
    cand_day = local.date() + timedelta(days=(THURSDAY - local.weekday()) % 7)
    if ts_utc >= _release_at(cand_day):
        cand_day += timedelta(days=7)
    return _release_at(cand_day)


def window_for_release(release: datetime) -> tuple[datetime, datetime]:
    """[start, end) for a release Thursday: start inclusive, end exclusive."""
    day = release.astimezone(UK).date()
    return _release_at(day - timedelta(days=7)), _release_at(day)


def add_week_column(df: pd.DataFrame, ts_col: str = "gkg_ts", out_col: str = "week_release") -> pd.DataFrame:
    """Vectorised assignment of each row to its release-Thursday (a date)."""
    ts = pd.to_datetime(df[ts_col].astype(str), format="%Y%m%d%H%M%S", utc=True)
    local = ts.dt.tz_convert(UK).dt.tz_localize(None)  # wall-clock UK time
    days = (THURSDAY - local.dt.day_of_week) % 7
    cand = local.dt.normalize() + pd.to_timedelta(days, unit="D") + pd.Timedelta(hours=12)
    cand = cand.where(local < cand, cand + pd.Timedelta(days=7))  # at/after release -> next week
    out = df.copy()
    out[out_col] = cand.dt.date
    return out
