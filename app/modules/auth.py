"""POST /api/v1/auth/login | refresh | logout - same rules as AuthService (lockout, timing equalisation, refresh-token
rotation with reuse detection that revokes every session of the user)."""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import secrets
import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from .. import db
from ..common import audit, envelope, times
from ..common.errors import ApiException, ErrorCode
from ..config import get_settings
from ..security import passwords, tokens
from ..security.deps import current_user
from ..security.permissions import resolver
from ..security.principal import AuthPrincipal
from . import screens

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
_DUMMY_HASH: str | None = None


class LoginRequest(BaseModel):
    tenantCode: str | None = None
    login: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=200)


class RefreshRequest(BaseModel):
    refreshToken: str = Field(min_length=1)


def sha256(v: str) -> str:
    return hashlib.sha256(v.encode()).hexdigest()


def _dummy() -> str:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = passwords.hash_password(str(uuid.uuid4()))
    return _DUMMY_HASH


def _is_locked(u: dict, now: dt.datetime) -> bool:
    lu = times.as_utc(u["locked_until"])
    return lu is not None and lu > now


def current_user_dto(u: dict, tenant: dict | None, perms) -> dict:
    return {"id": u["id"], "tenantId": u["tenant_id"], "tenantCode": tenant and tenant["code"],
            "tenantName": tenant and tenant["name"], "platform": u["tenant_id"] is None,
            "displayName": u["display_name"], "email": u["email"], "phone": u["phone"], "locale": u["locale"],
            "timezone": u["timezone"], "parentUserId": u["parent_user_id"],
            "role": {"id": u["role_id"], "code": u["role_code"], "description": u.get("role_description")},
            "permissions": sorted(perms), "lastLoginAt": u["last_login_at"]}


_USER_SQL = ("SELECT u.id, u.tenant_id, u.parent_user_id, u.email, u.phone, u.display_name, u.password_hash, "
             "u.role_id, u.status, u.locale, u.timezone, u.failed_login_count, u.locked_until, u.last_login_at, "
             "r.code AS role_code, r.description AS role_description FROM dbo.users u "
             "JOIN dbo.roles r ON r.role_id = u.role_id WHERE u.deleted_at IS NULL ")


def _issue(conn, user: dict, tenant: dict | None, now: dt.datetime, request: Request) -> dict:
    s = get_settings()
    raw = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    c = audit.client_var.get()
    if conn.dialect.name == "mssql":
        db.execute(conn, "INSERT INTO dbo.user_refresh_tokens (tenant_id, user_id, token_hash, issued_at, expires_at, "
                         "user_agent, ip_address) VALUES (:t, :u, :h, :i, :e, :ua, :ip)",
                   t=user["tenant_id"], u=user["id"], h=sha256(raw), i=times.to_db(now),
                   e=times.to_db(now + s.td("refresh_token_ttl")), ua=(c.get("user_agent") or "")[:300] or None,
                   ip=c.get("ip"))
    else:
        db.execute(conn, "INSERT INTO dbo.user_refresh_tokens (id, tenant_id, user_id, token_hash, issued_at, "
                         "expires_at, user_agent, ip_address) VALUES (:id, :t, :u, :h, :i, :e, :ua, :ip)",
                   id=str(uuid.uuid4()), t=user["tenant_id"], u=user["id"], h=sha256(raw), i=times.to_db(now),
                   e=times.to_db(now + s.td("refresh_token_ttl")), ua=(c.get("user_agent") or "")[:300] or None,
                   ip=c.get("ip"))
    perms = (resolver.platform_permissions() if user["tenant_id"] is None else
             resolver.tenant_role_permissions(user["tenant_id"], user["role_id"], user["role_code"]))
    access = tokens.issue_access_token(user["id"], user["tenant_id"], user["role_code"], perms, now)
    return {"accessToken": access, "tokenType": "Bearer", "expiresIn": tokens.access_ttl_seconds(),
            "refreshToken": raw, "refreshExpiresIn": tokens.refresh_ttl_seconds(),
            "user": current_user_dto(user, tenant, perms), "screens": screens.screens_for(conn, perms)}


@router.post("/login")
def login(body: LoginRequest, request: Request):
    s, now = get_settings(), times.now()
    login_ = body.login.strip()
    failure: ApiException | None = None
    result = None
    with db.transaction() as conn:    # commits failed-login counters even though we then raise
        platform = not (body.tenantCode and body.tenantCode.strip())
        tenant = None
        if not platform:
            tenant = db.one(conn, "SELECT id, code, name, status FROM dbo.tenants WHERE code = :c",
                            c=body.tenantCode.strip())
            if tenant and tenant["status"] != "ACTIVE":
                tenant = None
        if platform:
            cands = db.rows(conn, _USER_SQL + "AND u.tenant_id IS NULL AND (u.email = :l OR u.phone = :l)", l=login_)
        elif tenant:
            cands = db.rows(conn, _USER_SQL + "AND u.tenant_id = :t AND (u.email = :l OR u.phone = :l)",
                            t=tenant["id"], l=login_)
        else:
            cands = []
        user = cands[0] if len(cands) == 1 else None
        if user is None or not user["password_hash"]:
            passwords.matches(body.password, _dummy())   # equalise timing
            failure = ApiException(ErrorCode.INVALID_CREDENTIALS)
        elif _is_locked(user, now) or user["status"] != "ACTIVE":
            audit.record(conn, user["tenant_id"], user["id"], "LOGIN_REJECTED", "USER", user["id"])
            failure = ApiException(ErrorCode.INVALID_CREDENTIALS)
        elif not passwords.matches(body.password, user["password_hash"]):
            n = (user["failed_login_count"] or 0) + 1
            locked_until = times.to_db(now + s.td("lock_duration")) if n >= s.max_failed_logins else None
            db.execute(conn, "UPDATE dbo.users SET failed_login_count = :n, locked_until = :lu, updated_at = :now "
                             "WHERE id = :id", n=0 if locked_until else n, lu=locked_until, now=times.to_db(now),
                       id=user["id"])
            audit.record(conn, user["tenant_id"], user["id"], "LOGIN_FAILED", "USER", user["id"])
            failure = ApiException(ErrorCode.INVALID_CREDENTIALS)
        else:
            db.execute(conn, "UPDATE dbo.users SET failed_login_count = 0, locked_until = NULL, last_login_at = :now, "
                             "updated_at = :now WHERE id = :id", now=times.to_db(now), id=user["id"])
            user["last_login_at"] = now
            audit.record(conn, user["tenant_id"], user["id"], "LOGIN_SUCCESS", "USER", user["id"])
            result = _issue(conn, user, tenant if not platform else None, now, request)
    if failure:
        raise failure
    return envelope.ok(result)


@router.post("/refresh")
def refresh(body: RefreshRequest, request: Request):
    now = times.now()
    failure: ApiException | None = None
    result = None
    with db.transaction() as conn:
        tok = db.one(conn, "SELECT id, tenant_id, user_id, expires_at, revoked_at FROM dbo.user_refresh_tokens "
                           "WHERE token_hash = :h", h=sha256(body.refreshToken))
        if not tok:
            failure = ApiException(ErrorCode.INVALID_TOKEN)
        elif tok["revoked_at"] is not None:   # reuse of a rotated token: kill every session of the user
            db.execute(conn, "UPDATE dbo.user_refresh_tokens SET revoked_at = :now WHERE user_id = :u AND "
                             "revoked_at IS NULL", now=times.to_db(now), u=tok["user_id"])
            audit.record(conn, tok["tenant_id"], tok["user_id"], "REFRESH_TOKEN_REUSE", "USER", tok["user_id"])
            failure = ApiException(ErrorCode.INVALID_TOKEN)
        elif times.as_utc(tok["expires_at"]) <= now:
            failure = ApiException(ErrorCode.INVALID_TOKEN)
        else:
            user = db.one(conn, _USER_SQL + "AND u.id = :id", id=tok["user_id"])
            tenant = None
            if not user or user["status"] != "ACTIVE" or user["tenant_id"] != tok["tenant_id"]:
                failure = ApiException(ErrorCode.INVALID_TOKEN)
            elif user["tenant_id"] is not None:
                tenant = db.one(conn, "SELECT id, code, name, status FROM dbo.tenants WHERE id = :id",
                                id=user["tenant_id"])
                if not tenant or tenant["status"] != "ACTIVE":
                    failure = ApiException(ErrorCode.INVALID_TOKEN)
            if failure is None:
                db.execute(conn, "UPDATE dbo.user_refresh_tokens SET revoked_at = :now WHERE id = :id",
                           now=times.to_db(now), id=str(tok["id"]))
                result = _issue(conn, user, tenant, now, request)
    if failure:
        raise failure
    return envelope.ok(result)


@router.post("/logout")
def logout(body: RefreshRequest, me: AuthPrincipal = Depends(current_user)):
    with db.transaction() as conn:
        db.execute(conn, "UPDATE dbo.user_refresh_tokens SET revoked_at = :now WHERE token_hash = :h AND user_id = :u "
                         "AND revoked_at IS NULL", now=times.to_db(times.now()), h=sha256(body.refreshToken),
                   u=me.user_id)
    return envelope.ok(None)


def revoke_all(conn, user_id: int, keep_token_id: str | None = None) -> None:
    db.execute(conn, "UPDATE dbo.user_refresh_tokens SET revoked_at = :now WHERE user_id = :u AND revoked_at IS NULL "
                     "AND (:keep IS NULL OR id <> :keep)", now=times.to_db(times.now()), u=user_id, keep=keep_token_id)
