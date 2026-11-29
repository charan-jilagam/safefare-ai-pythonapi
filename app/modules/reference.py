"""Reference data (BSJ 1.6, 1.7, 5.7): protocols, device models, object types, alarm types + status catalog."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import db
from ..common import audit, envelope
from ..common.errors import ApiException, ErrorCode
from ..common.util import truncate
from ..security.deps import current_user, require
from ..security.principal import AuthPrincipal
from ..vendor import first
from ..vendor.api import bsj
from ..vendor.first import Local
from ..vendor.status import VendorResult
from .status_catalog import catalog

router = APIRouter(prefix="/api/v1/reference", tags=["reference"])
MAX_CODE, MAX_LABEL, MAX_NAME = 40, 120, 60


def _protocols(conn) -> list[dict]:
    return [{"code": r["code"], "name": r["name"]} for r in db.rows(conn, "SELECT code, name FROM dbo.protocols ORDER BY code")]


@router.get("/protocols")
def protocols(me: AuthPrincipal = Depends(current_user)):
    with db.read_only() as c:
        return envelope.listing(_protocols(c))


def _local_models(conn) -> list[dict]:
    names = {p["code"]: p["name"] for p in _protocols(conn)}
    models = db.rows(conn, "SELECT id, name FROM dbo.device_models ORDER BY name")
    links: dict = {}
    for r in db.rows(conn, "SELECT model_id, protocol_code FROM dbo.device_model_protocols ORDER BY protocol_code"):
        links.setdefault(r["model_id"], []).append({"code": r["protocol_code"], "name": names.get(r["protocol_code"])})
    return [{"id": m["id"], "name": m["name"], "protocols": links.get(m["id"], [])} for m in models]


def _upsert_models(conn, data: list[dict]) -> None:
    known = {p["code"] for p in _protocols(conn)}
    for t in data:
        name = t.get("name")
        if not name or not name.strip() or len(name) > MAX_NAME:
            continue
        mid = db.scalar(conn, "SELECT id FROM dbo.device_models WHERE name = :n", n=name)
        if mid is None:
            mid = db.insert_returning_id(conn, "device_models", {"name": name})
        db.execute(conn, "DELETE FROM dbo.device_model_protocols WHERE model_id = :m", m=mid)
        for p in t.get("protocols") or []:
            if p.get("key") is None or p.get("value") is None:
                continue
            if p["key"] not in known:
                db.execute(conn, "INSERT INTO dbo.protocols (code, name) VALUES (:c, :n)", c=p["key"],
                           n=truncate(p["value"], 20))
                known.add(p["key"])
            db.execute(conn, "INSERT INTO dbo.device_model_protocols (model_id, protocol_code) VALUES (:m, :c)",
                       m=mid, c=p["key"])


@router.get("/device-models")
def device_models(me: AuthPrincipal = Depends(current_user)):
    t = me.tenant_id

    def persist(data):
        with db.transaction() as c:
            _upsert_models(c, data)
            return _local_models(c)

    def local():
        with db.read_only() as c:
            rows = _local_models(c)
        return Local(rows, not rows, None)
    s = first.read(bsj.get_terminal_types(t), lambda d: len(d) == 0, persist,
                   lambda d: [{"id": None, "name": x["name"], "protocols": [
                       {"code": p["key"], "name": p.get("value")} for p in (x.get("protocols") or [])
                       if p.get("key") is not None]} for x in d if x.get("name")], local)
    return envelope.sourced(s.data, len(s.data), s.info)


def _local_object_types(conn, category) -> list[dict]:
    rows = db.rows(conn, "SELECT id, name, category FROM dbo.object_types WHERE (:c IS NULL OR category = :c) "
                         "ORDER BY category, name", c=category)
    return [{"id": r["id"], "name": r["name"], "category": r["category"]} for r in rows]


@router.get("/object-types")
def object_types(category: int | None = Query(None, ge=1, le=4), me: AuthPrincipal = Depends(current_user)):
    t = me.tenant_id
    by_cat: dict[int, list] = {}
    combined: VendorResult | None = None
    for cat in ([category] if category else [1, 2, 3, 4]):
        r = bsj.get_device_types(t, cat)
        if not r.is_success:
            combined = r
            break
        by_cat[cat] = r.data or []
    if combined is None:
        combined = VendorResult.success(by_cat)

    def persist(data):
        with db.transaction() as c:
            for cat, items in data.items():
                for o in items:
                    if o.get("id") is None or o.get("en") is None:
                        continue
                    if db.scalar(c, "SELECT COUNT(*) FROM dbo.object_types WHERE id = :i", i=o["id"]):
                        db.execute(c, "UPDATE dbo.object_types SET name = :n, category = :c WHERE id = :i",
                                   n=truncate(o["en"], MAX_NAME), c=cat, i=o["id"])
                    else:
                        db.execute(c, "INSERT INTO dbo.object_types (id, name, category) VALUES (:i, :n, :c)",
                                   i=o["id"], n=truncate(o["en"], MAX_NAME), c=cat)
            return _local_object_types(c, category)

    def map_only(data):
        out = [{"id": o["id"], "name": truncate(o["en"], MAX_NAME), "category": cat}
               for cat, items in data.items() for o in items if o.get("id") is not None]
        return sorted(out, key=lambda x: (x["category"], x["name"] or ""))

    def local():
        with db.read_only() as c:
            rows = _local_object_types(c, category)
        return Local(rows, not rows, None)
    s = first.read(combined, lambda d: all(not v for v in d.values()), persist, map_only, local)
    return envelope.sourced(s.data, len(s.data), s.info)


def _alarm_dto(r: dict) -> dict:
    return {"id": r["id"], "code": r["code"], "label": r["label"], "category": r["category"],
            "defaultSeverity": r["default_severity"], "active": bool(r["is_active"])}


def _local_alarm_types(conn, category, active) -> list[dict]:
    rows = db.rows(conn, "SELECT id, code, label, category, default_severity, is_active FROM dbo.alarm_types WHERE "
                         "(:c IS NULL OR category = :c) AND (:a IS NULL OR is_active = :a) ORDER BY category, id",
                   c=category, a=None if active is None else int(active))
    return [_alarm_dto(r) for r in rows]


def upsert_alarm_types(conn, data: list[dict]) -> None:
    for a in data:
        if a.get("id") is None or a.get("type") is None or not 1 <= a["type"] <= 5 or a.get("label") is None:
            continue
        code = truncate(a.get("value") or f"ALARM_{a['id']}", MAX_CODE)
        now = db.scalar(conn, "SELECT 1")  # noqa: F841 (keeps sqlite/mssql parity of a trivial roundtrip)
        if db.scalar(conn, "SELECT COUNT(*) FROM dbo.alarm_types WHERE id = :i", i=a["id"]):
            db.execute(conn, "UPDATE dbo.alarm_types SET code = :c, label = :l, category = :k WHERE id = :i",
                       c=code, l=truncate(a["label"], MAX_LABEL), k=a["type"], i=a["id"])
        else:
            db.execute(conn, "INSERT INTO dbo.alarm_types (id, code, label, category, default_severity, is_active) "
                             "VALUES (:i, :c, :l, :k, 3, 1)", i=a["id"], c=code, l=truncate(a["label"], MAX_LABEL),
                       k=a["type"])


@router.get("/alarm-types")
def alarm_types(category: int | None = Query(None, ge=1, le=5), active: bool | None = None,
                me: AuthPrincipal = Depends(current_user)):
    t = me.tenant_id

    def persist(data):
        with db.transaction() as c:
            upsert_alarm_types(c, data)
            return _local_alarm_types(c, category, active)

    def local():
        with db.read_only() as c:
            rows = _local_alarm_types(c, category, active)
        return Local(rows, not rows, None)
    s = first.read(bsj.alarm_types(t, 0), lambda d: len(d) == 0, persist,
                   lambda d: [{"id": a["id"], "code": truncate(a.get("value"), MAX_CODE),
                               "label": truncate(a.get("label"), MAX_LABEL), "category": a["type"],
                               "defaultSeverity": 3, "active": True} for a in d
                              if a.get("id") is not None and a.get("type") is not None
                              and (category is None or a["type"] == category) and (active is None or active)], local)
    return envelope.sourced(s.data, len(s.data), s.info)


@router.get("/statuses")
def statuses(me: AuthPrincipal = Depends(current_user)):
    return envelope.ok(catalog())


class AlarmTypeUpdate(BaseModel):
    defaultSeverity: int | None = Field(None, ge=1, le=4)
    active: bool | None = None


@router.patch("/alarm-types/{aid}")
def update_alarm_type(aid: int, body: AlarmTypeUpdate, me: AuthPrincipal = Depends(require("reference.manage"))):
    with db.transaction() as c:
        r = db.one(c, "SELECT id, code, label, category, default_severity, is_active FROM dbo.alarm_types WHERE id = :i", i=aid)
        if not r:
            raise ApiException.not_found("Alarm type")
        if body.defaultSeverity is not None:
            r["default_severity"] = body.defaultSeverity
        if body.active is not None:
            r["is_active"] = int(body.active)
        db.execute(c, "UPDATE dbo.alarm_types SET default_severity = :s, is_active = :a WHERE id = :i",
                   s=r["default_severity"], a=r["is_active"], i=aid)
        audit.record(c, me.tenant_id_or_none(), me.user_id, "ALARM_TYPE_UPDATE", "ALARM_TYPE", aid, None,
                     {"defaultSeverity": r["default_severity"], "active": bool(r["is_active"])})
        return envelope.ok(_alarm_dto(r))
