"""User administration (/api/v1/users): list/tree/get/create/update/status/password reset/unlock/delete."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, field_validator

from .. import db
from ..common import audit, envelope, paging, times
from ..common.errors import ApiException, ErrorCode
from ..common.util import blank_to_none
from ..security import passwords
from ..security.deps import require
from ..security.permissions import resolver
from ..security.principal import AuthPrincipal
from . import auth

router = APIRouter(prefix="/api/v1/users", tags=["users"])
PHONE = r"^[+0-9 ()-]{5,30}$"
LOCALE = r"^[a-z]{2}(_[A-Z]{2})?$"
EMAIL = r"^[^@\s]+@[^@\s]+$"
SORTS = {"displayName": "u.display_name", "email": "u.email", "createdAt": "u.created_at", "lastLoginAt": "u.last_login_at"}

SELECT = ("SELECT u.id, u.tenant_id, u.display_name, u.email, u.phone, u.status, u.role_id, r.code AS role_code, "
          "r.description AS role_description, u.parent_user_id, u.locale, u.timezone, u.failed_login_count, u.locked_until, "
          "u.last_login_at, u.created_at, u.updated_at FROM dbo.users u JOIN dbo.roles r ON r.role_id = u.role_id")


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


def _locked(u: dict) -> bool:
    lu = times.as_utc(u["locked_until"])
    return lu is not None and lu > times.now()


def _role(u: dict) -> dict:
    return {"id": u["role_id"], "code": u["role_code"], "description": u["role_description"]}


def _summary(u: dict) -> dict:
    return {"id": u["id"], "displayName": u["display_name"], "email": u["email"], "phone": u["phone"], "status": u["status"],
            "role": _role(u), "parentUserId": u["parent_user_id"], "locked": _locked(u),
            "lastLoginAt": _f(u["last_login_at"]), "createdAt": _f(u["created_at"])}


def _detail(u: dict) -> dict:
    return {"id": u["id"], "displayName": u["display_name"], "email": u["email"], "phone": u["phone"], "status": u["status"],
            "role": _role(u), "parentUserId": u["parent_user_id"], "locked": _locked(u), "locale": u["locale"],
            "timezone": u["timezone"], "failedLoginCount": u["failed_login_count"], "lockedUntil": _f(u["locked_until"]),
            "lastLoginAt": _f(u["last_login_at"]), "createdAt": _f(u["created_at"]), "updatedAt": _f(u["updated_at"])}


def _load(conn, me: AuthPrincipal, uid: int) -> dict:
    u = db.one(conn, SELECT + " WHERE (:t = 0 OR u.tenant_id = :t) AND u.id = :id AND u.deleted_at IS NULL",
               t=me.tenant_id, id=uid)
    if not u:
        raise ApiException.not_found("User")
    return u


def _role_perms(me: AuthPrincipal, role_id: int, role_code: str) -> frozenset[str]:
    return resolver.tenant_role_permissions(me.tenant_id, role_id, role_code)


def _manageable(conn, me: AuthPrincipal, uid: int) -> dict:
    u = _load(conn, me, uid)
    if not set(me.permissions) >= set(_role_perms(me, u["role_id"], u["role_code"])):
        raise ApiException.forbidden("You cannot change a user whose role has permissions you do not hold")
    return u


def _assignable_role(conn, me: AuthPrincipal, role_id: int) -> dict:
    r = db.one(conn, "SELECT role_id, code, description FROM dbo.roles WHERE role_id = :i", i=role_id)
    if not r:
        raise ApiException(ErrorCode.INVALID_REFERENCE, "Role does not exist")
    if not set(me.permissions) >= set(_role_perms(me, r["role_id"], r["code"])):
        raise ApiException.forbidden("You cannot assign a role with permissions you do not hold")
    return r


def _snapshot(u: dict) -> dict:
    return {"displayName": u["display_name"], "email": u["email"], "phone": u["phone"], "roleCode": u["role_code"],
            "parentUserId": u["parent_user_id"], "status": u["status"]}


def _require_contact(email, phone):
    if email is None and phone is None:
        raise ApiException(ErrorCode.CONTACT_REQUIRED)


def _not_self(me, u, message):
    if u["id"] == me.user_id:
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, message)


@router.get("")
def list_users(keyword: str | None = None, status: str | None = None, roleId: int | None = None,
               parentUserId: int | None = None, pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
               sort: str | None = None, me: AuthPrincipal = Depends(require("user.read"))):
    if status is not None and status not in ("ACTIVE", "INVITED", "DISABLED"):
        raise ApiException(ErrorCode.INVALID_VALUE, "status must be ACTIVE, INVITED or DISABLED")
    like = blank_to_none(keyword.strip().lower() if keyword else None)
    like = None if like is None else f"%{like}%"
    order = paging.sort_clause(sort, SORTS, "u.display_name ASC")
    where = (" WHERE (:t = 0 OR u.tenant_id = :t) AND u.deleted_at IS NULL AND (:st IS NULL OR u.status = :st) "
             "AND (:role IS NULL OR u.role_id = :role) AND (:par IS NULL OR u.parent_user_id = :par) "
             "AND (:kw IS NULL OR LOWER(u.display_name) LIKE :kw OR LOWER(u.email) LIKE :kw OR u.phone LIKE :kw)")
    p = {"t": me.tenant_id, "st": status, "role": roleId, "par": parentUserId, "kw": like}
    with db.read_only() as c:
        total = int(db.scalar(c, "SELECT COUNT(*) FROM dbo.users u" + where, **p) or 0)
        rows = db.rows(c, SELECT + where + " " + db.page_clause(c.dialect.name, f"{order}, u.id",
                                                                paging.offset(pageNumber, pageSize), pageSize), **p)
    return envelope.page([_summary(u) for u in rows], total)


@router.get("/tree")
def tree(me: AuthPrincipal = Depends(require("user.read"))):
    with db.read_only() as c:
        users = db.rows(c, SELECT + " WHERE (:t = 0 OR u.tenant_id = :t) AND u.deleted_at IS NULL ORDER BY u.display_name",
                        t=me.tenant_id)
    nodes = {u["id"]: {"id": u["id"], "displayName": u["display_name"], "roleCode": u["role_code"], "status": u["status"],
                       "children": []} for u in users}
    roots = []
    for u in users:
        parent = nodes.get(u["parent_user_id"]) if u["parent_user_id"] is not None else None
        (parent["children"] if parent else roots).append(nodes[u["id"]])
    return envelope.listing(roots)


@router.get("/{uid}")
def get_user(uid: int, me: AuthPrincipal = Depends(require("user.read"))):
    with db.read_only() as c:
        return envelope.ok(_detail(_load(c, me, uid)))


class CreateUser(BaseModel):
    displayName: str = Field(min_length=1, max_length=150)
    email: str | None = Field(None, max_length=320, pattern=EMAIL)
    phone: str | None = Field(None, pattern=PHONE)
    password: str = Field(max_length=72)
    roleId: int
    parentUserId: int | None = None
    locale: str | None = Field(None, pattern=LOCALE)
    timezone: str | None = Field(None, max_length=50)

    @field_validator("displayName")
    @classmethod
    def _n(cls, v):
        if not v.strip():
            raise ValueError("must not be blank")
        return v


class UpdateUser(BaseModel):
    displayName: str = Field(min_length=1, max_length=150)
    email: str | None = Field(None, max_length=320, pattern=EMAIL)
    phone: str | None = Field(None, pattern=PHONE)
    roleId: int
    parentUserId: int | None = None
    locale: str | None = Field(None, pattern=LOCALE)
    timezone: str | None = Field(None, max_length=50)


class StatusBody(BaseModel):
    status: str

    @field_validator("status")
    @classmethod
    def _s(cls, v):
        if v not in ("ACTIVE", "DISABLED"):
            raise ValueError("status must be ACTIVE or DISABLED")
        return v


class PasswordReset(BaseModel):
    newPassword: str = Field(max_length=72)


@router.post("")
def create_user(body: CreateUser, me: AuthPrincipal = Depends(require("user.create"))):
    t = me.require_tenant()
    email, phone = blank_to_none(body.email.strip() if body.email else None), blank_to_none(body.phone.strip() if body.phone else None)
    _require_contact(email, phone)
    passwords.check_policy(body.password, email, phone)
    with db.transaction() as c:
        role = _assignable_role(c, me, body.roleId)
        parent = body.parentUserId if body.parentUserId is not None else (None if me.is_platform else me.user_id)
        if parent is not None:
            _load(c, me, parent)
        now = times.to_db(times.now())
        uid = db.insert_returning_id(c, "users", {
            "tenant_id": t, "display_name": body.displayName.strip(), "email": email, "phone": phone,
            "role_id": role["role_id"], "parent_user_id": parent, "locale": body.locale or "en",
            "timezone": body.timezone, "password_hash": passwords.hash_password(body.password), "status": "ACTIVE",
            "failed_login_count": 0, "created_at": now, "updated_at": now})
        u = _load(c, me, uid)
        audit.record(c, t, me.user_id, "USER_CREATE", "USER", uid, None, _snapshot(u))
        return envelope.created(_detail(u))


def _validate_parent(conn, me, user, parent_id):
    if parent_id is None:
        return
    seen, cur = set(), parent_id
    while cur is not None:
        if cur == user["id"] or cur in seen:
            raise ApiException(ErrorCode.INVALID_PARENT, "Parent would create a cycle")
        seen.add(cur)
        p = db.one(conn, "SELECT id, parent_user_id FROM dbo.users WHERE (:t = 0 OR tenant_id = :t) AND id = :i "
                         "AND deleted_at IS NULL", t=me.tenant_id, i=cur)
        if not p:
            raise ApiException(ErrorCode.INVALID_PARENT, "Parent user does not exist")
        cur = p["parent_user_id"]


@router.put("/{uid}")
def update_user(uid: int, body: UpdateUser, me: AuthPrincipal = Depends(require("user.update"))):
    email, phone = blank_to_none(body.email.strip() if body.email else None), blank_to_none(body.phone.strip() if body.phone else None)
    _require_contact(email, phone)
    with db.transaction() as c:
        u = _manageable(c, me, uid)
        before = _snapshot(u)
        role_id = u["role_id"]
        if role_id != body.roleId:
            if u["id"] == me.user_id:
                raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "You cannot change your own role")
            role_id = _assignable_role(c, me, body.roleId)["role_id"]
            resolver.invalidate_user(uid)
        parent = u["parent_user_id"]
        if parent != body.parentUserId:
            _validate_parent(c, me, u, body.parentUserId)
            parent = body.parentUserId
        db.execute(c, "UPDATE dbo.users SET display_name = :n, email = :e, phone = :p, role_id = :r, parent_user_id = :par, "
                      "locale = COALESCE(:loc, locale), timezone = :tz, updated_at = :now WHERE id = :id",
                   n=body.displayName.strip(), e=email, p=phone, r=role_id, par=parent, loc=body.locale, tz=body.timezone,
                   now=times.to_db(times.now()), id=uid)
        after = _load(c, me, uid)
        audit.record(c, u["tenant_id"], me.user_id, "USER_UPDATE", "USER", uid, before, _snapshot(after))
        return envelope.ok(_detail(after))


@router.patch("/{uid}/status")
def set_status(uid: int, body: StatusBody, me: AuthPrincipal = Depends(require("user.update"))):
    with db.transaction() as c:
        u = _manageable(c, me, uid)
        _not_self(me, u, "You cannot change your own status")
        db.execute(c, "UPDATE dbo.users SET status = :s, updated_at = :now WHERE id = :id", s=body.status,
                   now=times.to_db(times.now()), id=uid)
        resolver.invalidate_user(uid)
        if body.status == "DISABLED":
            auth.revoke_all(c, uid, None)
        audit.record(c, u["tenant_id"], me.user_id, "USER_STATUS", "USER", uid, None, {"status": body.status})
        return envelope.ok(_detail(_load(c, me, uid)))


@router.post("/{uid}/password")
def reset_password(uid: int, body: PasswordReset, me: AuthPrincipal = Depends(require("user.update"))):
    with db.transaction() as c:
        u = _manageable(c, me, uid)
        passwords.check_policy(body.newPassword, u["email"], u["phone"])
        db.execute(c, "UPDATE dbo.users SET password_hash = :h, failed_login_count = 0, locked_until = NULL, updated_at = :now "
                      "WHERE id = :id", h=passwords.hash_password(body.newPassword), now=times.to_db(times.now()), id=uid)
        auth.revoke_all(c, uid, None)
        audit.record(c, u["tenant_id"], me.user_id, "USER_PASSWORD_RESET", "USER", uid, None, None)
    return envelope.ok(None)


@router.post("/{uid}/unlock")
def unlock(uid: int, me: AuthPrincipal = Depends(require("user.update"))):
    with db.transaction() as c:
        u = _manageable(c, me, uid)
        db.execute(c, "UPDATE dbo.users SET failed_login_count = 0, locked_until = NULL WHERE id = :id", id=uid)
        audit.record(c, u["tenant_id"], me.user_id, "USER_UNLOCK", "USER", uid, None, None)
        return envelope.ok(_detail(_load(c, me, uid)))


@router.delete("/{uid}")
def delete_user(uid: int, me: AuthPrincipal = Depends(require("user.delete"))):
    with db.transaction() as c:
        u = _manageable(c, me, uid)
        _not_self(me, u, "You cannot delete yourself")
        if int(db.scalar(c, "SELECT COUNT(*) FROM dbo.users WHERE (:t = 0 OR tenant_id = :t) AND parent_user_id = :p "
                            "AND deleted_at IS NULL", t=me.tenant_id, p=uid) or 0) > 0:
            raise ApiException(ErrorCode.USER_HAS_SUBUSERS)
        db.execute(c, "UPDATE dbo.users SET deleted_at = :now, status = 'DISABLED' WHERE id = :id",
                   now=times.to_db(times.now()), id=uid)
        resolver.invalidate_user(uid)
        auth.revoke_all(c, uid, None)
        audit.record(c, u["tenant_id"], me.user_id, "USER_DELETE", "USER", uid, _snapshot(u), None)
    return envelope.ok(None)
