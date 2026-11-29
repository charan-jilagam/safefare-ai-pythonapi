"""Vendor users (BSJ 6.x): the vendor-side account tree. Mirrors VendorUserService."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, field_validator

from .. import db
from ..common import audit, envelope, times
from ..common.errors import ApiException, ErrorCode
from ..common.util import blank_to_none
from ..security.deps import require
from ..security.principal import AuthPrincipal
from ..vendor import first
from ..vendor.api import bsj
from ..vendor.first import Local, require_write_success

router = APIRouter(prefix="/api/v1/vendor-users", tags=["vendor-users"])


def _positive(v):
    return None if v is None or v <= 0 else v


def _upsert(conn, t: int, vendor_user_id: int, parent, user_name, name, email, phone, white_ip, remark, weight,
            key_owner: bool) -> None:
    now = times.to_db(times.now())
    vals = dict(t=t, v=vendor_user_id, p=_positive(parent), un=user_name, n=name, e=email, ph=phone, w=white_ip,
                r=remark, wt=weight, k=key_owner, now=now)
    n = db.execute(conn, """UPDATE dbo.vendor_users SET parent_vendor_user_id=:p, user_name=COALESCE(:un, user_name),
        name=COALESCE(:n, name), email=:e, phone=:ph, white_ip=COALESCE(:w, white_ip), remark=COALESCE(:r, remark),
        weight=COALESCE(:wt, weight), is_key_owner=:k, synced_at=:now, deleted_at=NULL
        WHERE tenant_id=:t AND vendor_user_id=:v""", **vals)
    if not n:
        db.execute(conn, """INSERT INTO dbo.vendor_users (tenant_id, vendor_user_id, parent_vendor_user_id, user_name, name,
            email, phone, white_ip, remark, weight, is_key_owner, synced_at, created_at) VALUES (:t, :v, :p, :un, :n,
            :e, :ph, :w, :r, :wt, :k, :now, :now)""", **vals)


def _active(conn, t: int) -> list[dict]:
    return db.rows(conn, "SELECT * FROM dbo.vendor_users WHERE tenant_id = :t AND deleted_at IS NULL ORDER BY id", t=t)


def _dto(r: dict, children=None) -> dict:
    return {"id": r["id"], "vendorUserId": r["vendor_user_id"], "parentVendorUserId": r["parent_vendor_user_id"],
            "userName": r["user_name"], "name": r["name"], "email": r["email"], "phone": r["phone"],
            "whiteIp": r["white_ip"], "remark": r["remark"], "keyOwner": bool(r["is_key_owner"]),
            "syncedAt": r["synced_at"], "children": children or []}


def _tree(rows: list[dict]) -> list[dict]:
    ids = {r["vendor_user_id"] for r in rows}
    by_parent: dict = {}
    roots = []
    for r in rows:
        p = r["parent_vendor_user_id"]
        if p is None or p not in ids:
            roots.append(r)
        by_parent.setdefault(p, []).append(r)

    def node(r):
        return _dto(r, [node(c) for c in by_parent.get(r["vendor_user_id"], [])])
    return [node(r) for r in roots]


def _unsaved(n: dict) -> dict:
    return {"id": None, "vendorUserId": n.get("id"), "parentVendorUserId": _positive(n.get("parentId")),
            "userName": n.get("userName"), "name": n.get("name"), "email": n.get("email"), "phone": n.get("phone"),
            "whiteIp": None, "remark": None, "keyOwner": False, "syncedAt": None,
            "children": [_unsaved(c) for c in (n.get("children") or [])]}


def _load(conn, t: int, uid: int) -> dict:
    r = db.one(conn, "SELECT * FROM dbo.vendor_users WHERE tenant_id = :t AND id = :id AND deleted_at IS NULL", t=t, id=uid)
    if not r:
        raise ApiException.not_found("Vendor user")
    return r


def key_owner_vendor_user_id(conn, t: int) -> int:
    r = db.one(conn, "SELECT vendor_user_id FROM dbo.vendor_users WHERE tenant_id = :t AND is_key_owner = 1 AND "
                     "deleted_at IS NULL", t=t)
    if r:
        return r["vendor_user_id"]
    u = require_write_success(bsj.current_user(t))
    if not isinstance(u, dict) or u.get("userId") is None:
        raise ApiException(ErrorCode.VENDOR_RESPONSE_INVALID)
    _upsert(conn, t, u["userId"], u.get("parentId"), u.get("userName"), None, u.get("email"), u.get("phone"),
            u.get("whiteIp"), u.get("remark"), None, True)
    return u["userId"]


def vendor_user_id(conn, t: int, local_id) -> int:
    return key_owner_vendor_user_id(conn, t) if local_id is None else _load(conn, t, local_id)["vendor_user_id"]


def _store_tree(conn, t, nodes, seen: set):
    for n in nodes:
        if n.get("id") is None:
            continue
        seen.add(n["id"])
        _upsert(conn, t, n["id"], n.get("parentId"), n.get("userName"), n.get("name"), n.get("email"), n.get("phone"),
                None, None, n.get("weight"), False)
        _store_tree(conn, t, n.get("children") or [], seen)


@router.get("")
def vu_tree(me: AuthPrincipal = Depends(require("vendor.user.read"))):
    t = me.tenant_id

    def persist(nodes):
        seen: set = set()
        with db.transaction() as c:
            _store_tree(c, t, nodes, seen)
            for r in _active(c, t):
                if r["vendor_user_id"] not in seen:
                    db.execute(c, "UPDATE dbo.vendor_users SET deleted_at = :now WHERE id = :id",
                               now=times.to_db(times.now()), id=r["id"])
            return _tree(_active(c, t))

    def local():
        with db.read_only() as c:
            rows = _active(c, t)
        synced = max((r["synced_at"] for r in rows if r["synced_at"]), default=None, key=times.as_utc)
        return Local(_tree(rows), not rows, times.as_utc(synced) if synced else None)
    s = first.read(bsj.user_tree(t), lambda d: len(d) == 0, persist, lambda d: [_unsaved(n) for n in d], local)
    return envelope.sourced(s.data, s.total, s.info)


@router.get("/current")
def vu_current(me: AuthPrincipal = Depends(require("vendor.user.read"))):
    t = me.tenant_id

    def persist(u):
        with db.transaction() as c:
            _upsert(c, t, u["userId"], u.get("parentId"), u.get("userName"), None, u.get("email"), u.get("phone"),
                    u.get("whiteIp"), u.get("remark"), None, True)
            return _dto(db.one(c, "SELECT * FROM dbo.vendor_users WHERE tenant_id = :t AND vendor_user_id = :v",
                               t=t, v=u["userId"]))

    def local():
        with db.read_only() as c:
            r = db.one(c, "SELECT * FROM dbo.vendor_users WHERE tenant_id = :t AND is_key_owner = 1 AND deleted_at IS NULL", t=t)
        return Local(_dto(r), False, times.as_utc(r["synced_at"])) if r else Local(None, True, None)
    s = first.read(bsj.current_user(t), lambda u: u.get("userId") is None, persist,
                   lambda u: {"id": None, "vendorUserId": u.get("userId"), "parentVendorUserId": _positive(u.get("parentId")),
                              "userName": u.get("userName"), "name": None, "email": u.get("email"),
                              "phone": u.get("phone"), "whiteIp": u.get("whiteIp"), "remark": u.get("remark"),
                              "keyOwner": True, "syncedAt": None, "children": []}, local)
    return envelope.sourced(s.data, s.total, s.info)


@router.get("/{uid}")
def vu_get(uid: int, me: AuthPrincipal = Depends(require("vendor.user.read"))):
    t = me.tenant_id
    with db.read_only() as c:
        local = _load(c, t, uid)

    def persist(u):
        with db.transaction() as c:
            _upsert(c, t, u["userId"], u.get("parentId"), u.get("userName"), None, u.get("email"), u.get("phone"),
                    u.get("whiteIp"), u.get("remark"), None, bool(local["is_key_owner"]))
            return _dto(db.one(c, "SELECT * FROM dbo.vendor_users WHERE tenant_id = :t AND vendor_user_id = :v",
                               t=t, v=u["userId"]))
    s = first.read(bsj.get_user(t, local["vendor_user_id"]), lambda u: u.get("userId") is None, persist,
                   lambda u: {**_dto(local), "id": local["id"], "vendorUserId": u.get("userId"),
                              "userName": u.get("userName"), "email": u.get("email"), "phone": u.get("phone"),
                              "whiteIp": u.get("whiteIp"), "remark": u.get("remark"), "syncedAt": None},
                   lambda: Local(_dto(local), False, times.as_utc(local["synced_at"])))
    return envelope.sourced(s.data, s.total, s.info)


class VuCreate(BaseModel):
    userName: str = Field(min_length=1, max_length=100)
    password: str
    email: str | None = Field(None, max_length=320)
    phone: str | None = Field(None, pattern=r"^[+0-9 ()-]{5,30}$")
    parentId: int | None = None


    @field_validator("password")
    @classmethod
    def _pw(cls, v: str) -> str:
        import re
        if not re.fullmatch(r"[A-Za-z0-9]{6,12}", v) or not re.search(r"[A-Za-z]", v) or not re.search(r"[0-9]", v):
            raise ValueError("6-12 letters and digits, at least one of each")
        return v


class VuUpdate(BaseModel):
    userName: str = Field(min_length=1, max_length=100)
    email: str | None = Field(None, max_length=320)
    phone: str | None = Field(None, pattern=r"^([+0-9 ()-]{5,30})?$")


@router.post("")
def vu_create(body: VuCreate, me: AuthPrincipal = Depends(require("vendor.user.create"))):
    t = me.tenant_id
    with db.transaction() as c:
        parent = key_owner_vendor_user_id(c, t) if body.parentId is None else _load(c, t, body.parentId)["vendor_user_id"]
    payload = {k: v for k, v in {"userName": body.userName.strip(), "email": blank_to_none(body.email),
                                 "password": body.password, "phone": blank_to_none(body.phone),
                                 "parentId": parent}.items() if v is not None}
    created = require_write_success(bsj.add_user(t, payload))
    if not isinstance(created, dict) or created.get("userId") is None:
        raise ApiException(ErrorCode.VENDOR_RESPONSE_INVALID)
    with db.transaction() as c:
        _upsert(c, t, created["userId"], created.get("parentId"), created.get("userName"), None, created.get("email"),
                created.get("phone"), created.get("whiteIp"), created.get("remark"), None, False)
        row = db.one(c, "SELECT * FROM dbo.vendor_users WHERE tenant_id = :t AND vendor_user_id = :v", t=t,
                     v=created["userId"])
        audit.record(c, t, me.user_id, "VENDOR_USER_CREATE", "VENDOR_USER", row["id"], None,
                     {"userName": body.userName, "vendorUserId": created["userId"], "parentVendorUserId": parent})
        return envelope.created(_dto(row))


@router.put("/{uid}")
def vu_update(uid: int, body: VuUpdate, me: AuthPrincipal = Depends(require("vendor.user.update"))):
    t = me.tenant_id
    with db.read_only() as c:
        local = _load(c, t, uid)
    updated = require_write_success(bsj.update_user(t, {"id": local["vendor_user_id"], "userName": body.userName.strip(),
                                                        "email": body.email or "", "phone": body.phone or ""}))
    with db.transaction() as c:
        _upsert(c, t, local["vendor_user_id"], (updated or {}).get("parentId") if isinstance(updated, dict) else None,
                body.userName.strip(), None, body.email or "", body.phone or "", None, None, None,
                bool(local["is_key_owner"]))
        row = db.one(c, "SELECT * FROM dbo.vendor_users WHERE tenant_id = :t AND vendor_user_id = :v", t=t,
                     v=local["vendor_user_id"])
        audit.record(c, t, me.user_id, "VENDOR_USER_UPDATE", "VENDOR_USER", uid, {"userName": local["user_name"] or ""},
                     {"userName": body.userName})
        return envelope.ok(_dto(row))


def _descendants(rows: list[dict], root: int) -> set[int]:
    result = {root}
    grew = True
    while grew:
        grew = False
        for r in rows:
            p = r["parent_vendor_user_id"]
            if p is not None and p in result and r["vendor_user_id"] not in result:
                result.add(r["vendor_user_id"])
                grew = True
    return result


@router.delete("/{uid}")
def vu_delete(uid: int, confirm: bool = False, me: AuthPrincipal = Depends(require("vendor.user.delete"))):
    t = me.tenant_id
    with db.read_only() as c:
        local = _load(c, t, uid)
    if local["is_key_owner"]:
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "The API key owner cannot be deleted")
    if not confirm:
        raise ApiException(ErrorCode.CONFIRMATION_REQUIRED, "Deleting a vendor user also deletes its groups and vehicles "
                                                            "at the vendor; repeat with confirm=true")
    require_write_success(bsj.delete_user(t, local["vendor_user_id"]))
    with db.transaction() as c:
        ids = _descendants(_active(c, t), local["vendor_user_id"])
        for v in ids:
            db.execute(c, "UPDATE dbo.vendor_users SET deleted_at = :now WHERE tenant_id = :t AND vendor_user_id = :v",
                       now=times.to_db(times.now()), t=t, v=v)
        audit.record(c, t, me.user_id, "VENDOR_USER_DELETE", "VENDOR_USER", uid,
                     {"vendorUserId": local["vendor_user_id"], "userName": local["user_name"] or ""}, None)
    return envelope.ok(None)
