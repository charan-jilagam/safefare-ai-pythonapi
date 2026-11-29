from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from . import times
from .errors import ApiException, ErrorCode


@dataclass(frozen=True)
class Range:
    start: dt.datetime
    end: dt.datetime

    @property
    def days(self) -> int:
        return max(1, (self.end - self.start).days + 1)


def of(frm: dt.datetime | None, to: dt.datetime | None, default_span: dt.timedelta, max_span: dt.timedelta) -> Range:
    end = times.now() if to is None else times.millis(times.as_utc(to))
    start = end - default_span if frm is None else times.millis(times.as_utc(frm))
    if not start < end:
        raise ApiException(ErrorCode.INVALID_VALUE, "from must be before to")
    if start + max_span < end:
        raise ApiException(ErrorCode.INVALID_VALUE, f"The time range may not exceed {max_span.days} days")
    return Range(start, end)


def today() -> Range:
    n = times.now()
    return Range(times.utc_day_start(n.date()), n)
