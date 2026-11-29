from __future__ import annotations

import json
from typing import Any

from .errors import ApiException, ErrorCode


def blank_to_none(v: str | None) -> str | None:
    return v.strip() if v and v.strip() else None


def truncate(v: str | None, n: int) -> str | None:
    return v if v is None or len(v) <= n else v[:n]


def jlist(v: Any) -> list:
    try:
        return json.loads(v) if isinstance(v, str) and v else []
    except ValueError:
        return []


def num(v: Any, cast=int):
    return None if v is None else cast(v)


def require_linked(vendor_id):
    if vendor_id is None:
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "This record is not linked to the vendor; no change was made")
    return vendor_id


def in_clause(prefix: str, values) -> tuple[str, dict]:
    keys = {f"{prefix}{i}": v for i, v in enumerate(list(values))}
    return ", ".join(f":{k}" for k in keys), keys


def lower_like(kw: str | None) -> str | None:
    return None if not kw or not kw.strip() else f"%{kw.strip().lower()}%"
