"""Authentication + tenant context as FastAPI dependencies. Behaviour mirrors FleetJwtAuthenticationConverter:
 * the token's tenant must match the user's; the user and tenant must be active
 * X-Tenant-Id / ?tenantId=: tenant users may only name their own tenant; platform users select any active tenant
 * a platform user without a tenant reads across all tenants (GET and read-only POSTs); a write needs a tenant, taken
   from the record in the path (/api/v1/<resource>/<id>/...) when there is one."""
from __future__ import annotations

import re
from typing import Callable

from fastapi import Depends, Request

from .. import db
from ..common.errors import ApiException, ErrorCode
from . import tokens
from .permissions import resolver
from .principal import AuthPrincipal

TENANT_HEADER, TENANT_PARAM = "X-Tenant-Id", "tenantId"
READ_ONLY_POSTS = {"/api/v1/assistant/ask", "/api/v1/dispatches/check"}
_ROUTES = [(re.compile(rf"^/api/v1/{re.escape(prefix)}/(\d+)(/.*)?$"), table) for prefix, table in [
    ("users", "users"), ("devices", "devices"), ("groups", "device_groups"), ("drivers", "drivers"),
    ("dispatches", "dispatches"), ("swap-requests", "dispatch_swap_requests"),
    ("leave-requests", "driver_leave_requests"), ("geofences", "geofences"), ("trips", "trips"),
    ("alarm-rules", "alarm_rules"), ("alerts", "alarms"), ("maintenance-reminders", "maintenance_reminders"),
    ("report-schedules", "report_schedules"), ("vendor-users", "vendor_users"), ("commands", "commands"),
    ("video/exports", "video_export_jobs")]]


def _record_tenant(path: str) -> tuple[bool, int | None]:
    for pattern, table in _ROUTES:
        m = pattern.match(path)
        if m:
            with db.read_only() as c:
                t = db.scalar(c, f"SELECT TOP 1 tenant_id FROM dbo.{table} WHERE id = :id", id=int(m.group(1))) \
                    if c.dialect.name == "mssql" else \
                    db.scalar(c, f"SELECT tenant_id FROM dbo.{table} WHERE id = :id LIMIT 1", id=int(m.group(1)))
            return True, t
    return False, None


def _trim(v: str | None) -> str | None:
    return v.strip() if v and v.strip() else None


def authenticate(request: Request) -> AuthPrincipal:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise ApiException(ErrorCode.UNAUTHENTICATED)
    claims = tokens.decode_access_token(auth[7:].strip())
    try:
        user_id = int(claims["sub"])
    except (KeyError, ValueError):
        raise ApiException(ErrorCode.INVALID_TOKEN)
    user = resolver.user(user_id)
    if not user or not user.active:
        raise ApiException(ErrorCode.INVALID_TOKEN)
    if claims.get("tid") != user.tenant_id:
        raise ApiException(ErrorCode.INVALID_TOKEN)
    if user.tenant_id is not None and not resolver.is_tenant_active(user.tenant_id):
        raise ApiException(ErrorCode.INVALID_TOKEN)
    perms = resolver.effective(user)

    header, param = _trim(request.headers.get(TENANT_HEADER)), _trim(request.query_params.get(TENANT_PARAM))
    if header and param and header != param:
        raise ApiException(ErrorCode.INVALID_TENANT, f"{TENANT_HEADER} and ?{TENANT_PARAM}= name different tenants")
    requested = header or param
    selected, all_tenants = None, False
    if not requested and user.tenant_id is None:
        read = request.method == "GET" or (request.method == "POST" and request.url.path in READ_ONLY_POSTS)
        is_record, rec_tenant = _record_tenant(request.url.path)
        if is_record and rec_tenant is not None:
            selected = rec_tenant
        elif is_record and not read:
            raise ApiException(ErrorCode.NOT_FOUND)
        else:
            all_tenants = read
    elif requested:
        try:
            req_id = int(requested)
            if req_id <= 0:
                raise ValueError
        except ValueError:
            raise ApiException(ErrorCode.INVALID_TENANT, f"{TENANT_HEADER} / ?{TENANT_PARAM}= must be a tenant id")
        if user.tenant_id is not None:
            if req_id != user.tenant_id:
                raise ApiException(ErrorCode.TENANT_ACCESS_DENIED)
        elif not resolver.is_tenant_active(req_id):
            raise ApiException(ErrorCode.INVALID_TENANT)
        else:
            selected = req_id
    return AuthPrincipal.of(user_id, user.tenant_id, selected, user.role_id, user.role_code, perms, all_tenants)


def current_user(request: Request) -> AuthPrincipal:
    return authenticate(request)


def require(*codes: str) -> Callable[..., AuthPrincipal]:
    """@PreAuthorize equivalent: the caller must hold at least one of the permission codes."""
    def dep(me: AuthPrincipal = Depends(current_user)) -> AuthPrincipal:
        if codes and not any(me.has(c) for c in codes):
            raise ApiException(ErrorCode.FORBIDDEN)
        return me
    return dep
