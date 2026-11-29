"""In-app notifications (+ push tokens). `notify()` / `users_with_roles()` are the service API other modules call."""
from __future__ import annotations

import json

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, Field, field_validator

from .. import db
from ..common import envelope, paging, times
from ..common.errors import ApiException, ErrorCode
from ..common.util import blank_to_none, truncate
from ..security.deps import current_user
from ..security.principal import AuthPrincipal

router = APIRouter(prefix="/api/v1", tags=["notifications"])

TYPE_ALARM, TYPE_AI_EVENT, TYPE_DISPATCH = "ALARM", "AI_EVENT", "DISPATCH"
TYPE_LEAVE, TYPE_SWAP, TYPE_SHIFT, TYPE_SENSOR = "LEAVE", "SWAP", "SHIFT", "SENSOR"


def notify(conn, tenant_id: int, user_id: int | None, type_: str, severity: int, title: str, body: str | None,
           ref_type: str | None, ref_id=None, details=None) -> None:
    """Insert one INAPP notification for a user of the tenant (silently skipped when the user is not in the tenant)."""
    if user_id is None:
        return
    now = times.to_db(times.now())
    db.execute(conn,
               "INSERT INTO dbo.notifications (tenant_id, user_id, type, severity, title, body, payload, ref_type, ref_id, "
               "channel, delivery, created_at, sent_at) "
               "SELECT :t, :u, :ty, :sev, :title, :body, :payload, :rt, :rid, 'INAPP', 'SENT', :now, :now "
               "WHERE EXISTS (SELECT 1 FROM dbo.users WHERE id = :u AND tenant_id = :t)",
               t=tenant_id, u=user_id, ty=type_, sev=severity, title=truncate(title, 200), body=truncate(body, 1000),
               payload="[]" if details is None else json.dumps(details, default=str), rt=ref_type,
               rid=None if ref_id is None else str(ref_id), now=now)


def users_with_roles(conn, tenant_id: int, roles: list[str]) -> list[int]:
    if not roles:
        return []
    names = {f"r{i}": r for i, r in enumerate(roles)}
    marks = ", ".join(f":{k}" for k in names)
    return [r["id"] for r in db.rows(
        conn, "SELECT u.id FROM dbo.users u JOIN dbo.roles r ON r.role_id = u.role_id WHERE u.tenant_id = :t "
              f"AND u.deleted_at IS NULL AND u.status = 'ACTIVE' AND r.code IN ({marks}) ORDER BY u.id", t=tenant_id, **names)]


_COLS = "id, type, severity, title, body, payload, ref_type, ref_id, created_at, read_at"


def _details(payload):
    try:
        v = json.loads(payload) if payload and payload.strip() else None
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


def _dto(r: dict) -> dict:
    read_at = times.as_utc(r["read_at"])
    f = lambda v: None if v is None else times.format_api(times.as_utc(v))  # noqa: E731
    return {"id": r["id"], "type": r["type"], "severity": r["severity"], "title": r["title"], "body": r["body"],
            "refType": r["ref_type"], "refId": r["ref_id"], "createdAt": f(r["created_at"]),
            "readAt": f(read_at), "read": read_at is not None, "details": _details(r["payload"])}


_WHERE = ("FROM dbo.notifications WHERE (:t = 0 OR tenant_id = :t) AND user_id = :u "
          "AND (:unread = 0 OR read_at IS NULL) AND (:type IS NULL OR type = :type)")


def _list(conn, me: AuthPrincipal, unread_only: bool, type_: str | None, page_no: int, size: int):
    p = dict(t=me.tenant_id, u=me.user_id, unread=int(unread_only), type=blank_to_none(type_))
    total = db.scalar(conn, f"SELECT COUNT(*) {_WHERE}", **p)
    rows = db.rows(conn, f"SELECT {_COLS} {_WHERE} " + db.page_clause(
        conn.dialect.name, "created_at DESC, id DESC", paging.offset(page_no, size), size), **p)
    return [_dto(r) for r in rows], int(total or 0)


@router.get("/notifications")
def list_notifications(unreadOnly: bool = False, type: str | None = None, pageNumber: int = Query(1, ge=1),
                       pageSize: int = Query(20, ge=1, le=100), me: AuthPrincipal = Depends(current_user)):
    with db.read_only() as c:
        items, total = _list(c, me, unreadOnly, type, pageNumber, pageSize)
    return envelope.page(items, total)


@router.get("/notifications/poll")
def poll(limit: int = Query(20, ge=1, le=50), me: AuthPrincipal = Depends(current_user)):
    with db.read_only() as c:
        unread = {r["type"]: int(r["n"]) for r in db.rows(
            c, "SELECT type, COUNT(*) AS n FROM dbo.notifications WHERE (:t = 0 OR tenant_id = :t) AND user_id = :u "
               "AND read_at IS NULL GROUP BY type", t=me.tenant_id, u=me.user_id)}

        def tab(type_):
            n = unread.get(type_, 0)
            return {"type": type_, "unread": n, "items": _list(c, me, True, type_, 1, limit)[0] if n else []}
        data = {"unreadTotal": sum(unread.values()), "aiEvents": tab(TYPE_AI_EVENT), "alarm": tab(TYPE_ALARM)}
    return envelope.ok(data)


@router.get("/notifications/unread-count")
def unread_count(me: AuthPrincipal = Depends(current_user)):
    with db.read_only() as c:
        n = db.scalar(c, "SELECT COUNT(*) FROM dbo.notifications WHERE (:t = 0 OR tenant_id = :t) AND user_id = :u "
                         "AND read_at IS NULL", t=me.tenant_id, u=me.user_id)
    return envelope.ok({"unread": int(n or 0)})


def _set_read(me: AuthPrincipal, nid: int, read: bool):
    with db.transaction() as c:
        n = db.execute(c, "UPDATE dbo.notifications SET read_at = CASE WHEN :r = 1 THEN COALESCE(read_at, :now) ELSE NULL END "
                          "WHERE (:t = 0 OR tenant_id = :t) AND user_id = :u AND id = :id",
                       r=int(read), now=times.to_db(times.now()), t=me.tenant_id, u=me.user_id, id=nid)
        if n == 0:
            raise ApiException.not_found("Notification")
        return envelope.ok(_dto(db.one(c, f"SELECT {_COLS} FROM dbo.notifications WHERE id = :id", id=nid)))


@router.post("/notifications/read-all")
def read_all(type: str | None = None, me: AuthPrincipal = Depends(current_user)):
    with db.transaction() as c:
        n = db.execute(c, "UPDATE dbo.notifications SET read_at = :now WHERE (:t = 0 OR tenant_id = :t) AND user_id = :u "
                          "AND read_at IS NULL AND (:type IS NULL OR type = :type)",
                       now=times.to_db(times.now()), t=me.tenant_id, u=me.user_id, type=blank_to_none(type))
    return envelope.ok({"updated": n})


@router.post("/notifications/{nid}/read")
def mark_read(nid: int, me: AuthPrincipal = Depends(current_user)):
    return _set_read(me, nid, True)


@router.post("/notifications/{nid}/unread")
def mark_unread(nid: int, me: AuthPrincipal = Depends(current_user)):
    return _set_read(me, nid, False)


# ---- push tokens --------------------------------------------------------------------------------------------
class PushTokenRequest(BaseModel):
    platform: str
    token: str = Field(min_length=1, max_length=500)
    locale: str | None = Field(None, max_length=10)

    @field_validator("platform")
    @classmethod
    def _platform(cls, v: str) -> str:
        if v not in ("ANDROID", "IOS", "WEB"):
            raise ValueError("must be ANDROID, IOS or WEB")
        return v

    @field_validator("token")
    @classmethod
    def _token(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v


class TokenRef(BaseModel):
    token: str = Field(min_length=1, max_length=500)


def _token_dto(r: dict) -> dict:
    f = lambda v: None if v is None else times.format_api(times.as_utc(v))  # noqa: E731
    return {"id": r["id"], "platform": r["platform"], "token": r["token"], "locale": r["locale"],
            "active": bool(r["active"]), "lastSeenAt": f(r["last_seen_at"]), "createdAt": f(r["created_at"])}


_TCOLS = "id, platform, token, locale, active, last_seen_at, created_at"


@router.get("/me/push-tokens")
def list_tokens(me: AuthPrincipal = Depends(current_user)):
    with db.read_only() as c:
        rows = db.rows(c, f"SELECT {_TCOLS} FROM dbo.push_tokens WHERE tenant_id = :t AND user_id = :u "
                          "ORDER BY last_seen_at DESC", t=me.tenant_id, u=me.user_id)
    return envelope.listing([_token_dto(r) for r in rows])


@router.post("/me/push-tokens")
def register_token(body: PushTokenRequest, me: AuthPrincipal = Depends(current_user)):
    if me.is_platform:
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "The Safe-Fare Admin cannot register push tokens")
    p = dict(t=me.tenant_id, u=me.user_id, pl=body.platform, tok=body.token.strip(), loc=blank_to_none(body.locale),
             now=times.to_db(times.now()))
    with db.transaction() as c:
        n = db.execute(c, "UPDATE dbo.push_tokens SET tenant_id = :t, user_id = :u, platform = :pl, locale = :loc, "
                          "active = 1, last_seen_at = :now WHERE token = :tok", **p)
        if n == 0:
            db.execute(c, "INSERT INTO dbo.push_tokens (tenant_id, user_id, platform, token, locale, last_seen_at) "
                          "VALUES (:t, :u, :pl, :tok, :loc, :now)", **p)
        return envelope.ok(_token_dto(db.one(c, f"SELECT {_TCOLS} FROM dbo.push_tokens WHERE token = :tok", tok=p["tok"])))


@router.delete("/me/push-tokens")
def unregister_token(body: TokenRef = Body(...), me: AuthPrincipal = Depends(current_user)):
    with db.transaction() as c:
        db.execute(c, "DELETE FROM dbo.push_tokens WHERE tenant_id = :t AND user_id = :u AND token = :tok",
                   t=me.tenant_id, u=me.user_id, tok=body.token.strip())
    return envelope.ok(None)
