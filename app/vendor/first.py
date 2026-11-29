"""Vendor-first read policy, applied identically by every vendor-backed GET:
 1. vendor success with data  -> persist (one transaction) and return it (source VENDOR); if storing fails the vendor
    data is still returned with persisted=False
 2. vendor success but empty  -> matching local data marked LOCAL/VENDOR_EMPTY, else the empty vendor result
 3. transient failure         -> local data marked LOCAL with the reason; none -> DATA_UNAVAILABLE
 4. anything else             -> error, no fallback"""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Generic, TypeVar

from ..common.errors import ApiException, ErrorCode
from . import errors
from .status import FallbackReason, VendorResult, VendorStatus

log = logging.getLogger(__name__)
T = TypeVar("T")
NO_VENDOR_DATA = "No data from vendor"


@dataclass(frozen=True)
class DataSourceInfo:
    source: str                              # VENDOR | LOCAL
    stale: bool
    fallback_reason: FallbackReason | None = None
    synced_at: dt.datetime | None = None
    persisted: bool | None = None
    message: str | None = None

    @staticmethod
    def vendor(persisted: bool) -> "DataSourceInfo":
        return DataSourceInfo("VENDOR", False, None, None, persisted, None)

    @staticmethod
    def vendor_empty() -> "DataSourceInfo":
        return DataSourceInfo("VENDOR", False, FallbackReason.VENDOR_EMPTY, None, False, NO_VENDOR_DATA)

    @staticmethod
    def local(reason: FallbackReason | None, synced_at: dt.datetime | None) -> "DataSourceInfo":
        return DataSourceInfo("LOCAL", True, reason, synced_at, None, _message(reason))

    def model_dump(self) -> dict:
        return {"source": self.source, "stale": self.stale,
                "fallbackReason": self.fallback_reason.value if self.fallback_reason else None,
                "syncedAt": self.synced_at, "persisted": self.persisted, "message": self.message}


def _message(reason: FallbackReason | None) -> str | None:
    if reason is None:
        return None
    if reason is FallbackReason.VENDOR_EMPTY:
        return NO_VENDOR_DATA + "; showing previously stored data"
    if reason is FallbackReason.NOT_LINKED_TO_VENDOR:
        return "Not linked to the vendor; showing locally stored data"
    return "Vendor unavailable; showing previously stored data"


@dataclass(frozen=True)
class Local(Generic[T]):
    data: T
    empty: bool
    synced_at: dt.datetime | None = None


@dataclass(frozen=True)
class Sourced(Generic[T]):
    data: T
    total: int | None
    info: DataSourceInfo


def read(vendor: VendorResult, is_empty: Callable[[Any], bool], persist_and_map: Callable[[Any], T],
         map_only: Callable[[Any], T], local: Callable[[], Local[T]]) -> Sourced[T]:
    if vendor.is_success:
        data = vendor.data
        if data is not None and not is_empty(data):
            try:
                return Sourced(persist_and_map(data), vendor.total, DataSourceInfo.vendor(True))
            except ApiException:
                raise
            except Exception:
                log.exception("Storing vendor data failed; returning vendor data without persisting")
                return Sourced(map_only(data), vendor.total, DataSourceInfo.vendor(False))
        stored = local()
        if not stored.empty:
            return Sourced(stored.data, None, DataSourceInfo.local(FallbackReason.VENDOR_EMPTY, stored.synced_at))
        return Sourced(stored.data if data is None else map_only(data), vendor.total, DataSourceInfo.vendor_empty())
    if vendor.status.fallback_allowed:
        stored = local()
        if stored.empty and vendor.status is not VendorStatus.NOT_LINKED:
            raise ApiException(ErrorCode.DATA_UNAVAILABLE)
        return Sourced(stored.data, None, DataSourceInfo.local(vendor.status.fallback_reason, stored.synced_at))
    raise errors.for_read(vendor)


require_write_success = errors.require_write_success
