"""Safe-Fare Admin: tenant management (/api/v1/platform, tenant.all)."""
from __future__ import annotations

from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import db
from ..common import audit, envelope, times
from ..common.errors import ApiException, ErrorCode
from ..common.util import blank_to_none
from ..security.deps import require
from ..security.permissions import resolver
from ..security.principal import AuthPrincipal

router = APIRouter(prefix="/api/v1/platform", tags=["platform"], dependencies=[Depends(require("tenant.all"))])
TENANT_HEADER = "X-Tenant-Id"
SELECT = ("SELECT t.id, t.code, t.name, t.status, t.timezone, t.s3_prefix, t.created_at, t.updated_at, "
          "(SELECT COUNT(*) FROM dbo.users u WHERE u.tenant_id = t.id AND u.deleted_at IS NULL) AS users, "
          "(SELECT COUNT(*) FROM dbo.devices d WHERE d.tenant_id = t.id AND d.deleted_at IS NULL) AS devices, "
          "(SELECT COUNT(*) FROM dbo.drivers r WHERE r.tenant_id = t.id AND r.deleted_at IS NULL) AS drivers "
          "FROM dbo.tenants t")


def _require_platform(me: AuthPrincipal):
    if not me.is_platform:
        raise ApiException.forbidden("Only the Safe-Fare Admin can access other tenants")


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


def _dto(r: dict, current) -> dict:
    return {"id": r["id"], "code": r["code"], "name": r["name"], "status": r["status"], "timezone": r["timezone"],
            "s3Prefix": r["s3_prefix"], "users": int(r["users"]), "devices": int(r["devices"]), "drivers": int(r["drivers"]),
            "current": r["id"] == current, "createdAt": _f(r["created_at"]), "updatedAt": _f(r["updated_at"])}


def _load(conn, tid: int, current) -> dict:
    r = db.one(conn, SELECT + " WHERE t.id = :i", i=tid)
    if not r:
        raise ApiException.not_found("Tenant")
    return _dto(r, current)


def _zone(value) -> str:
    z = blank_to_none(value.strip() if value else None)
    if z is None:
        return "UTC"
    try:
        return ZoneInfo(z).key
    except Exception:
        raise ApiException(ErrorCode.INVALID_VALUE, f"timezone: unknown time zone '{z}'")


def _snapshot(t: dict, copy_from=None) -> dict:
    m = {"code": t["code"], "name": t["name"], "status": t["status"], "timezone": t["timezone"], "s3Prefix": t["s3_prefix"]}
    if copy_from is not None:
        m["copyRolePermissionsFromTenantId"] = copy_from
    return m


class CreateTenant(BaseModel):
    code: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{1,49}$")
    name: str = Field(min_length=1, max_length=200)
    timezone: str | None = Field(None, max_length=50)
    status: str | None = Field(None, pattern=r"^(ACTIVE|SUSPENDED)$")
    s3Prefix: str | None = Field(None, max_length=100)
    copyRolePermissionsFromTenantId: int | None = None


class UpdateTenant(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    timezone: str | None = Field(None, max_length=50)
    status: str = Field(pattern=r"^(ACTIVE|SUSPENDED|CLOSED)$")


class SwitchTenant(BaseModel):
    tenantId: int


@router.get("/tenants")
def tenants(status: str | None = Query(None, pattern=r"^(ACTIVE|SUSPENDED|CLOSED)$"),
            me: AuthPrincipal = Depends(require("tenant.all"))):
    _require_platform(me)
    with db.read_only() as c:
        rows = db.rows(c, SELECT + " WHERE (:s IS NULL OR t.status = :s) ORDER BY t.code", s=status)
    cur = me.tenant_id_or_none()
    return envelope.ok([_dto(r, cur) for r in rows])


@router.get("/tenants/{tid}")
def tenant(tid: int, me: AuthPrincipal = Depends(require("tenant.all"))):
    _require_platform(me)
    with db.read_only() as c:
        return envelope.ok(_load(c, tid, me.tenant_id_or_none()))


@router.post("/tenants")
def create_tenant(body: CreateTenant, me: AuthPrincipal = Depends(require("tenant.all"))):
    _require_platform(me)
    code = body.code.strip().upper()
    prefix = blank_to_none(body.s3Prefix.strip() if body.s3Prefix else None) or f"safefare/{code.lower()}/"
    with db.transaction() as c:
        if db.one(c, "SELECT id FROM dbo.tenants WHERE code = :c", c=code):
            raise ApiException(ErrorCode.TENANT_CODE_TAKEN)
        if db.one(c, "SELECT id FROM dbo.tenants WHERE s3_prefix = :p", p=prefix):
            raise ApiException(ErrorCode.DUPLICATE, "S3 prefix is already used by another tenant")
        src = body.copyRolePermissionsFromTenantId
        if src is not None and not db.one(c, "SELECT id FROM dbo.tenants WHERE id = :i", i=src):
            raise ApiException(ErrorCode.INVALID_REFERENCE, "copyRolePermissionsFromTenantId: tenant not found")
        now = times.to_db(times.now())
        tid = db.insert_returning_id(c, "tenants", {
            "code": code, "name": body.name.strip(), "status": body.status or "ACTIVE", "s3_prefix": prefix,
            "timezone": _zone(body.timezone), "created_at": now, "updated_at": now})
        if src is not None:
            db.execute(c, "INSERT INTO dbo.role_permissions (tenant_id, role_id, permission_code) "
                          "SELECT :id, rp.role_id, rp.permission_code FROM dbo.role_permissions rp "
                          "JOIN dbo.permissions p ON p.code = rp.permission_code AND p.scope = 'TENANT' "
                          "WHERE rp.tenant_id = :src", id=tid, src=src)
        else:
            db.execute(c, "INSERT INTO dbo.role_permissions (tenant_id, role_id, permission_code) "
                          "SELECT :id, r.role_id, p.code FROM dbo.roles r JOIN dbo.permissions p ON p.scope = 'TENANT' "
                          "AND (p.code IN ('driver.app', 'own.data.read') OR p.code LIKE 'driver.app.%') "
                          "WHERE r.code = 'DRIVER'", id=tid)
        t = db.one(c, "SELECT id, code, name, status, timezone, s3_prefix FROM dbo.tenants WHERE id = :i", i=tid)
        audit.record(c, tid, me.user_id, "TENANT_CREATE", "TENANT", tid, None, _snapshot(t, src))
    resolver.invalidate_tenant(tid)
    resolver.invalidate_all_roles()
    with db.read_only() as c:
        return envelope.created(_load(c, tid, me.tenant_id_or_none()))


@router.put("/tenants/{tid}")
def update_tenant(tid: int, body: UpdateTenant, me: AuthPrincipal = Depends(require("tenant.all"))):
    _require_platform(me)
    with db.transaction() as c:
        t = db.one(c, "SELECT id, code, name, status, timezone, s3_prefix FROM dbo.tenants WHERE id = :i", i=tid)
        if not t:
            raise ApiException.not_found("Tenant")
        db.execute(c, "UPDATE dbo.tenants SET name = :n, timezone = :z, status = :s, updated_at = :now WHERE id = :i",
                   n=body.name.strip(), z=_zone(body.timezone), s=body.status, now=times.to_db(times.now()), i=tid)
        after = db.one(c, "SELECT id, code, name, status, timezone, s3_prefix FROM dbo.tenants WHERE id = :i", i=tid)
        audit.record(c, tid, me.user_id, "TENANT_UPDATE", "TENANT", tid, _snapshot(t), _snapshot(after))
    resolver.invalidate_tenant(tid)
    with db.read_only() as c:
        return envelope.ok(_load(c, tid, me.tenant_id_or_none()))


@router.delete("/tenants/{tid}")
def close_tenant(tid: int, me: AuthPrincipal = Depends(require("tenant.all"))):
    _require_platform(me)
    with db.transaction() as c:
        t = db.one(c, "SELECT id, code, name, status, timezone, s3_prefix FROM dbo.tenants WHERE id = :i", i=tid)
        if not t:
            raise ApiException.not_found("Tenant")
        if t["status"] != "CLOSED":
            db.execute(c, "UPDATE dbo.tenants SET status = 'CLOSED', updated_at = :now WHERE id = :i",
                       now=times.to_db(times.now()), i=tid)
            audit.record(c, tid, me.user_id, "TENANT_CLOSE", "TENANT", tid, _snapshot(t), {**_snapshot(t), "status": "CLOSED"})
    resolver.invalidate_tenant(tid)
    return envelope.ok(None)


@router.post("/switch-tenant")
def switch_tenant(body: SwitchTenant, me: AuthPrincipal = Depends(require("tenant.all"))):
    _require_platform(me)
    with db.transaction() as c:
        t = db.one(c, "SELECT id, code, name FROM dbo.tenants WHERE id = :i AND status = 'ACTIVE'", i=body.tenantId)
        if not t:
            raise ApiException(ErrorCode.INVALID_TENANT)
        audit.record(c, t["id"], me.user_id, "TENANT_SELECT", "TENANT", t["id"], None,
                     {"tenantCode": t["code"], "fromTenantId": str(me.tenant_id_or_none())})
    return envelope.ok({"tenantId": t["id"], "code": t["code"], "name": t["name"], "header": TENANT_HEADER})
