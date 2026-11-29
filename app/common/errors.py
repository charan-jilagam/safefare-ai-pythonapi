from __future__ import annotations

from enum import Enum


class ErrorCode(Enum):
    # (http status, default message)
    VALIDATION_FAILED = (400, "Request validation failed")
    MALFORMED_REQUEST = (400, "Malformed request")
    INVALID_VALUE = (400, "Invalid value")
    INVALID_REFERENCE = (400, "Referenced record does not exist")
    CONTACT_REQUIRED = (400, "Email or phone is required")
    PASSWORD_POLICY = (400, "Password does not meet the password policy")
    CURRENT_PASSWORD_INCORRECT = (400, "Current password is incorrect")
    INVALID_PARENT = (400, "Invalid parent")
    VENDOR_REQUEST_REJECTED = (400, "The vendor rejected the request parameters")
    TENANT_REQUIRED = (400, "Select a tenant (X-Tenant-Id header) for this operation")
    INVALID_TENANT = (400, "The selected tenant does not exist or is not active")
    UNAUTHENTICATED = (401, "Authentication required")
    INVALID_CREDENTIALS = (401, "Invalid credentials")
    INVALID_TOKEN = (401, "Invalid or expired token")
    FORBIDDEN = (403, "Access denied")
    TENANT_ACCESS_DENIED = (403, "You cannot access another tenant's data")
    VENDOR_PERMISSION_DENIED = (403, "The vendor denied access to this resource")
    NOT_FOUND = (404, "Resource not found")
    METHOD_NOT_ALLOWED = (405, "Method not allowed")
    DUPLICATE = (409, "Duplicate record")
    EMAIL_TAKEN = (409, "Email is already in use")
    PHONE_TAKEN = (409, "Phone is already in use")
    TENANT_CODE_TAKEN = (409, "Tenant code is already in use")
    ROLE_CODE_TAKEN = (409, "Role code is already in use")
    MENU_KEY_TAKEN = (409, "Menu key is already in use")
    IC_CARD_TAKEN = (409, "IC card number is already in use")
    TERMINAL_NO_TAKEN = (409, "Device ID (terminal number) is already in use")
    ROLE_IN_USE = (409, "Role is assigned to users")
    PROTECTED_ROLE = (409, "This role cannot be changed or deleted")
    PLATFORM_PERMISSION = (409, "Platform permissions cannot be assigned to tenant roles")
    PERMISSION_CODE_TAKEN = (409, "Permission code is already in use")
    USER_HAS_SUBUSERS = (409, "User has active sub-users")
    MENU_HAS_CHILDREN = (409, "Menu item has child items")
    GROUP_HAS_DEVICES = (409, "Group contains devices; deleting it also deletes them at the vendor")
    CHARGEABLE_CHANGE = (409, "Changing the device type may deduct vendor coins; confirmation required")
    RESOURCE_IN_USE = (409, "Record is referenced by other data")
    OPERATION_NOT_ALLOWED = (409, "Operation not allowed")
    CONFIRMATION_REQUIRED = (409, "This operation is irreversible, affects a vehicle or costs vendor coins; "
                                  "repeat it with confirm=true")
    INTERNAL_ERROR = (500, "Unexpected server error")
    VENDOR_AUTH_FAILED = (502, "The vendor rejected the platform credentials")
    VENDOR_RESPONSE_INVALID = (502, "The vendor returned an unexpected response")
    SERVICE_UNAVAILABLE = (503, "Service temporarily unavailable")
    VENDOR_UNAVAILABLE = (503, "The vendor is unavailable; no change was made")
    VENDOR_NOT_CONFIGURED = (503, "Vendor access is not configured for this tenant; no change was made")
    DATA_UNAVAILABLE = (503, "The vendor is unavailable and no locally stored data exists")
    VENDOR_OUTCOME_UNKNOWN = (504, "The vendor did not confirm the outcome; check the current state before retrying")

    @property
    def status(self) -> int:
        return self.value[0]

    @property
    def default_message(self) -> str:
        return self.value[1]


class ApiException(Exception):
    """Business error with a stable code; the message is safe to return to clients."""

    def __init__(self, code: ErrorCode, message: str | None = None, field_errors: list[dict] | None = None):
        super().__init__(message or code.default_message)
        self.code = code
        self.message = message or code.default_message
        self.field_errors = field_errors or []

    @staticmethod
    def not_found(what: str) -> "ApiException":
        return ApiException(ErrorCode.NOT_FOUND, f"{what} not found")

    @staticmethod
    def forbidden(message: str) -> "ApiException":
        return ApiException(ErrorCode.FORBIDDEN, message)
