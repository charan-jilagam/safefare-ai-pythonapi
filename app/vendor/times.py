"""Vendor date-time handling. 'yyyy-MM-dd HH:mm:ss' in the configured vendor zone; recording files (4.1) use the
compact yyyyMMddHHmmss. Java Date.toString() forms ("Tue Oct 24 17:36:49 CST 2023") are ambiguous -> None."""
from __future__ import annotations

import datetime as dt
import re
from zoneinfo import ZoneInfo

from ..common.times import UTC, as_utc

_DT = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
_D = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_C = re.compile(r"^\d{14}$")


class VendorTimes:
    def __init__(self, zone: str | ZoneInfo):
        self.zone = ZoneInfo(zone) if isinstance(zone, str) else zone

    def parse(self, value: str | None) -> dt.datetime | None:
        if value is None:
            return None
        v = str(value).strip()
        try:
            if _DT.match(v):
                return dt.datetime.strptime(v, "%Y-%m-%d %H:%M:%S").replace(tzinfo=self.zone).astimezone(UTC)
            if _D.match(v):
                return dt.datetime.strptime(v, "%Y-%m-%d").replace(tzinfo=self.zone).astimezone(UTC)
            if _C.match(v):
                return dt.datetime.strptime(v, "%Y%m%d%H%M%S").replace(tzinfo=self.zone).astimezone(UTC)
        except ValueError:
            return None
        return None

    def format(self, instant: dt.datetime | None) -> str | None:
        if instant is None:
            return None
        return as_utc(instant).astimezone(self.zone).strftime("%Y-%m-%d %H:%M:%S")

    def date(self, instant: dt.datetime | None) -> dt.date | None:
        return None if instant is None else as_utc(instant).astimezone(self.zone).date()
