"""Maps non-successful vendor outcomes to client-facing errors. Vendor messages are never exposed."""
from ..common.errors import ApiException, ErrorCode
from .status import VendorResult, VendorStatus as S


def _http_client_error(status: int | None) -> ApiException:
    if status in (401, 403):
        return ApiException(ErrorCode.VENDOR_AUTH_FAILED)
    if status == 404:
        return ApiException(ErrorCode.NOT_FOUND, "The vendor reported that the resource does not exist")
    return ApiException(ErrorCode.VENDOR_REQUEST_REJECTED)


def for_read(r: VendorResult) -> ApiException:
    """For reads whose failure does not allow a local fallback."""
    return {
        S.BAD_REQUEST: lambda: ApiException(ErrorCode.VENDOR_REQUEST_REJECTED),
        S.PERMISSION_DENIED: lambda: ApiException(ErrorCode.VENDOR_PERMISSION_DENIED),
        S.AUTH_FAILED: lambda: ApiException(ErrorCode.VENDOR_AUTH_FAILED),
        S.HTTP_CLIENT_ERROR: lambda: _http_client_error(r.http_status),
        S.UNKNOWN_CODE: lambda: ApiException(ErrorCode.VENDOR_RESPONSE_INVALID),
        S.INVALID_RESPONSE: lambda: ApiException(ErrorCode.VENDOR_RESPONSE_INVALID),
    }.get(r.status, lambda: ApiException(ErrorCode.DATA_UNAVAILABLE))()


def for_write(r: VendorResult) -> ApiException:
    """Distinguishes 'certainly not applied' from 'may have been applied' (VENDOR_OUTCOME_UNKNOWN)."""
    s = r.status
    if s is S.NOT_CONFIGURED:
        return ApiException(ErrorCode.VENDOR_NOT_CONFIGURED)
    if s is S.NOT_LINKED:
        return ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "This record is not linked to the vendor; no change was made")
    if s is S.NETWORK_ERROR:
        return ApiException(ErrorCode.VENDOR_OUTCOME_UNKNOWN if r.maybe_sent else ErrorCode.VENDOR_UNAVAILABLE)
    if s in (S.TIMEOUT, S.VENDOR_TIMEOUT, S.HTTP_SERVER_ERROR, S.INVALID_RESPONSE, S.UNKNOWN_CODE):
        return ApiException(ErrorCode.VENDOR_OUTCOME_UNKNOWN)
    if s in (S.RATE_LIMITED, S.VENDOR_FAILURE):
        return ApiException(ErrorCode.VENDOR_UNAVAILABLE)
    if s is S.BAD_REQUEST:
        return ApiException(ErrorCode.VENDOR_REQUEST_REJECTED)
    if s is S.PERMISSION_DENIED:
        return ApiException(ErrorCode.VENDOR_PERMISSION_DENIED)
    if s is S.AUTH_FAILED:
        return ApiException(ErrorCode.VENDOR_AUTH_FAILED)
    if s is S.HTTP_CLIENT_ERROR:
        return _http_client_error(r.http_status)
    raise ValueError("Not a failure")


def require_write_success(result: VendorResult):
    if not result.is_success:
        raise for_write(result)
    return result.data
