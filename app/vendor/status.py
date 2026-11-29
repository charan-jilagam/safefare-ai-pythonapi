from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Generic, TypeVar

T = TypeVar("T")


class FallbackReason(str, Enum):
    VENDOR_EMPTY = "VENDOR_EMPTY"
    VENDOR_NOT_CONFIGURED = "VENDOR_NOT_CONFIGURED"
    VENDOR_UNREACHABLE = "VENDOR_UNREACHABLE"
    VENDOR_TIMEOUT = "VENDOR_TIMEOUT"
    VENDOR_RATE_LIMITED = "VENDOR_RATE_LIMITED"
    VENDOR_ERROR = "VENDOR_ERROR"
    VENDOR_INVALID_RESPONSE = "VENDOR_INVALID_RESPONSE"
    NOT_LINKED_TO_VENDOR = "NOT_LINKED_TO_VENDOR"


class VendorStatus(Enum):
    # (fallback allowed for reads, reason)
    SUCCESS = (False, None)
    NOT_CONFIGURED = (True, FallbackReason.VENDOR_NOT_CONFIGURED)
    NOT_LINKED = (True, FallbackReason.NOT_LINKED_TO_VENDOR)
    NETWORK_ERROR = (True, FallbackReason.VENDOR_UNREACHABLE)
    TIMEOUT = (True, FallbackReason.VENDOR_TIMEOUT)
    HTTP_SERVER_ERROR = (True, FallbackReason.VENDOR_ERROR)
    HTTP_CLIENT_ERROR = (False, None)
    INVALID_RESPONSE = (True, FallbackReason.VENDOR_INVALID_RESPONSE)
    VENDOR_FAILURE = (True, FallbackReason.VENDOR_ERROR)        # code 500
    RATE_LIMITED = (True, FallbackReason.VENDOR_RATE_LIMITED)   # code 503
    VENDOR_TIMEOUT = (True, FallbackReason.VENDOR_TIMEOUT)      # code 505
    BAD_REQUEST = (False, None)                                 # code 400
    AUTH_FAILED = (False, None)                                 # code 504
    PERMISSION_DENIED = (False, None)                           # code 401
    UNKNOWN_CODE = (False, None)

    @property
    def fallback_allowed(self) -> bool:
        return self.value[0]

    @property
    def fallback_reason(self) -> FallbackReason | None:
        return self.value[1]


@dataclass(frozen=True)
class VendorResult(Generic[T]):
    status: VendorStatus
    data: Any = None
    total: int | None = None
    http_status: int | None = None
    vendor_code: int | None = None
    vendor_message: str | None = None   # logs only, never returned to clients
    maybe_sent: bool = False            # False only when the request certainly did not reach the vendor

    @property
    def is_success(self) -> bool:
        return self.status is VendorStatus.SUCCESS

    @staticmethod
    def not_configured() -> "VendorResult":
        return VendorResult(VendorStatus.NOT_CONFIGURED)

    @staticmethod
    def not_linked() -> "VendorResult":
        return VendorResult(VendorStatus.NOT_LINKED)

    @staticmethod
    def success(data: Any, total: int | None = None) -> "VendorResult":
        return VendorResult(VendorStatus.SUCCESS, data, total, 200, 200, "Success", True)

    @staticmethod
    def failure(status: VendorStatus, http_status=None, vendor_code=None, message=None, maybe_sent=False):
        return VendorResult(status, None, None, http_status, vendor_code, message, maybe_sent)
