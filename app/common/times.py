"""Timestamps are stored as UTC datetime2(3); API output is written in the configured zone with its offset
(2026-11-17T18:01:48+05:30). Naive datetimes inside the app always mean UTC."""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from ..config import get_settings

UTC = dt.timezone.utc


def now() -> dt.datetime:
    """Current UTC time, aware, truncated to milliseconds."""
    n = dt.datetime.now(UTC)
    return n.replace(microsecond=(n.microsecond // 1000) * 1000)


def millis(v: dt.datetime | None) -> dt.datetime | None:
    return None if v is None else v.replace(microsecond=(v.microsecond // 1000) * 1000)


def as_utc(v: dt.datetime | None) -> dt.datetime | None:
    """Aware UTC datetime from a DB value (naive = UTC) or any aware value."""
    if v is None:
        return None
    if isinstance(v, str):                      # SQLite (tests) hands back ISO text
        v = dt.datetime.fromisoformat(v)
    return v.replace(tzinfo=UTC) if v.tzinfo is None else v.astimezone(UTC)


def to_db(v: dt.datetime | None) -> dt.datetime | None:
    """Naive UTC wall clock for binding a datetime2 parameter."""
    if v is None:
        return None
    return as_utc(v).replace(tzinfo=None)


def api_zone() -> ZoneInfo:
    return ZoneInfo(get_settings().api_time_zone)


def format_api(v: dt.datetime) -> str:
    v = as_utc(v).astimezone(api_zone())
    s = v.isoformat(timespec="milliseconds") if v.microsecond else v.isoformat(timespec="seconds")
    return s


def parse_instant(s: str) -> dt.datetime:
    """ISO-8601 with Z/offset (naive input is taken as UTC)."""
    s = s.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    return as_utc(dt.datetime.fromisoformat(s))


def utc_day_start(day: dt.date) -> dt.datetime:
    return dt.datetime(day.year, day.month, day.day, tzinfo=UTC)


def today_utc() -> dt.date:
    return dt.datetime.now(UTC).date()
