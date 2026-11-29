from __future__ import annotations

from typing import Mapping, TypeVar

from .errors import ApiException, ErrorCode

T = TypeVar("T")
DEFAULT_PAGE_NUMBER = 1
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


def clamp(page_number: int, page_size: int) -> tuple[int, int]:
    return max(1, page_number), max(1, min(page_size, MAX_PAGE_SIZE))


def offset(page_number: int, page_size: int) -> int:
    return (page_number - 1) * page_size


def sort_clause(value: str | None, allowed: Mapping[str, str], fallback: str) -> str:
    """Parse 'field,asc|desc' against an allow-list of API field -> SQL column; returns 'col DIR'."""
    if not value or not value.strip():
        return fallback
    parts = value.split(",", 1)
    col = allowed.get(parts[0].strip())
    if col is None:
        raise ApiException(ErrorCode.INVALID_VALUE, "Unsupported sort field")
    direction = (parts[1].strip().lower() if len(parts) > 1 else "asc")
    if direction not in ("asc", "desc"):
        raise ApiException(ErrorCode.INVALID_VALUE, "Sort direction must be asc or desc")
    return f"{col} {direction.upper()}"


def slice_list(items: list[T], page_number: int, page_size: int) -> tuple[list[T], int]:
    start = min(offset(page_number, page_size), len(items))
    return items[start:start + page_size], len(items)
