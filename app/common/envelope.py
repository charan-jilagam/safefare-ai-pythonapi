"""Response envelope shared by every endpoint: {code, msg, data, total, extend} (vendor convention)."""
from __future__ import annotations

import datetime as dt
import decimal
from enum import Enum
from typing import Any

from fastapi.responses import JSONResponse

from .times import format_api

SUCCESS = "Success"


def _jsonable(o: Any) -> Any:
    if o is None or isinstance(o, (str, int, float, bool)):
        return o
    if isinstance(o, dt.datetime):
        return format_api(o)
    if isinstance(o, dt.date):
        return o.isoformat()
    if isinstance(o, dt.time):
        return o.isoformat()
    if isinstance(o, decimal.Decimal):
        return float(o)
    if isinstance(o, Enum):
        return o.name
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_jsonable(v) for v in o]
    if hasattr(o, "model_dump"):
        return _jsonable(o.model_dump())
    if hasattr(o, "__dict__"):
        return _jsonable(vars(o))
    return str(o)


class Envelope(JSONResponse):
    def __init__(self, code: int = 200, msg: str = SUCCESS, data: Any = None, total: int | None = None,
                 extend: Any = None, status_code: int | None = None, headers: dict | None = None):
        body = {"code": code, "msg": msg, "data": _jsonable(data), "total": total, "extend": _jsonable(extend)}
        super().__init__(content=body, status_code=status_code or code, headers=headers)


def ok(data: Any = None, total: int | None = None, extend: Any = None) -> Envelope:
    return Envelope(200, SUCCESS, data, total, extend)


def created(data: Any = None) -> Envelope:
    return Envelope(201, SUCCESS, data)


def accepted(data: Any = None, extend: Any = None) -> Envelope:
    return Envelope(202, "Accepted", data, None, extend)


def listing(items: list) -> Envelope:
    return Envelope(200, SUCCESS, items, len(items))


def page(items: list, total: int) -> Envelope:
    return Envelope(200, SUCCESS, items, total)


def sourced(data: Any, total: int | None, info: "Any") -> Envelope:
    msg = info.message if info is not None and getattr(info, "message", None) else SUCCESS
    return Envelope(200, msg, data, total, info)


def error(status: int, msg: str, details: dict | None) -> Envelope:
    return Envelope(status, msg, None, None, details)
