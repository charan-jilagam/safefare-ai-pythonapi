"""Alarm rules: how alarms of chosen types are handled (stored; applying them needs alarm ingestion hooks, as in Java)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, field_validator, model_validator

from .. import db
from ..common import audit, envelope, paging, times
from ..common.errors import ApiException, ErrorCode
from ..common.util import in_clause
from ..security.deps import require
from ..security.principal import AuthPrincipal

router = APIRouter(prefix="/api/v1/alarm-rules", tags=["alarm-rules"])
MODES = ("HIDE", "DISPLAY_ONLY", "PROCESS", "HIGH_PRIORITY")
OUTCOMES = ("CONFIRMED_ALARM", "FALSE_POSITIVE", "TEST", "DISPATCH_EMERGENCY", "DISPATCH_TERMINAL", "VOICE_COMMAND")

SELECT = ("SELECT r.id, r.tenant_id, r.name, r.handling_mode, r.process_mode, r.auto_outcome, r.popup_enabled, "
          "r.notify_enabled, r.sound_enabled, r.group_id, g.name AS group_name, r.priority, r.enabled, r.created_at, "
          "r.updated_at FROM dbo.alarm_rules r LEFT JOIN dbo.device_groups g ON g.id = r.group_id")


class RuleRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    handlingMode: str
    processMode: str | None = None
    autoOutcome: str | None = None
    popupEnabled: bool | None = None
    notifyEnabled: bool | None = None
    soundEnabled: bool | None = None
    enabled: bool | None = None
    groupId: int | None = None
    priority: int | None = Field(None, ge=1, le=1000)
    alarmTypeIds: list[int] = Field(min_length=1, max_length=500)

    @field_validator("handlingMode")
    @classmethod
    def _m(cls, v):
        if v not in MODES:
            raise ValueError("invalid handlingMode")
        return v

    @field_validator("processMode")
    @classmethod
    def _p(cls, v):
        if v is not None and v not in ("AUTO", "MANUAL"):
            raise ValueError("processMode must be AUTO or MANUAL")
        return v

    @field_validator("autoOutcome")
    @classmethod
    def _o(cls, v):
        if v is not None and v not in OUTCOMES:
            raise ValueError("invalid autoOutcome")
        return v

    @model_validator(mode="after")
    def _blank(self):
        if not self.name.strip():
            raise ValueError("name must not be blank")
        return self


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


def _types(conn, tenant_id: int, rule_ids: list[int]) -> dict:
    out: dict = {}
    if not rule_ids:
        return out
    m, p = in_clause("i", rule_ids)
    for r in db.rows(conn, "SELECT rt.rule_id, t.id, t.label, t.category FROM dbo.alarm_rule_types rt "
                           "JOIN dbo.alarm_rules r ON r.id = rt.rule_id AND (:t = 0 OR r.tenant_id = :t) "
                           f"JOIN dbo.alarm_types t ON t.id = rt.alarm_type_id WHERE rt.rule_id IN ({m}) ORDER BY t.label",
                     t=tenant_id, **p):
        out.setdefault(r["rule_id"], []).append({"id": r["id"], "label": r["label"], "category": r["category"]})
    return out


def _dto(r: dict, types: list) -> dict:
    return {"id": r["id"], "name": r["name"], "handlingMode": r["handling_mode"], "processMode": r["process_mode"],
            "autoOutcome": r["auto_outcome"], "popupEnabled": bool(r["popup_enabled"]),
            "notifyEnabled": bool(r["notify_enabled"]), "soundEnabled": bool(r["sound_enabled"]),
            "groupId": r["group_id"], "groupName": r["group_name"], "priority": r["priority"],
            "enabled": bool(r["enabled"]), "alarmTypes": types, "createdAt": _f(r["created_at"]),
            "updatedAt": _f(r["updated_at"])}


def _get(conn, tenant_id: int, rid: int) -> dict:
    r = db.one(conn, SELECT + " WHERE (:t = 0 OR r.tenant_id = :t) AND r.id = :id", t=tenant_id, id=rid)
    if not r:
        raise ApiException.not_found("Alarm rule")
    return r


@router.get("")
def list_rules(enabled: bool | None = None, handlingMode: str | None = None, pageNumber: int = Query(1, ge=1),
               pageSize: int = Query(20, ge=1, le=100), me: AuthPrincipal = Depends(require("alarm.rule.read"))):
    if handlingMode is not None and handlingMode not in MODES:
        raise ApiException(ErrorCode.INVALID_VALUE, "handlingMode must be one of " + ", ".join(MODES))
    where = (" WHERE (:t = 0 OR r.tenant_id = :t) AND (:en IS NULL OR r.enabled = :en) "
             "AND (:mode IS NULL OR r.handling_mode = :mode)")
    p = {"t": me.tenant_id, "en": None if enabled is None else int(enabled), "mode": handlingMode}
    with db.read_only() as c:
        total = int(db.scalar(c, "SELECT COUNT(*) FROM dbo.alarm_rules r" + where, **p) or 0)
        rows = db.rows(c, SELECT + where + " " + db.page_clause(c.dialect.name, "r.priority, r.name",
                                                                paging.offset(pageNumber, pageSize), pageSize), **p)
        types = _types(c, me.tenant_id, [r["id"] for r in rows])
    return envelope.page([_dto(r, types.get(r["id"], [])) for r in rows], total)


@router.get("/{rid}")
def get_rule(rid: int, me: AuthPrincipal = Depends(require("alarm.rule.read"))):
    with db.read_only() as c:
        r = _get(c, me.tenant_id, rid)
        return envelope.ok(_dto(r, _types(c, me.tenant_id, [rid]).get(rid, [])))


def _validate(conn, tenant_id: int, req: RuleRequest) -> list[int]:
    process = req.handlingMode == "PROCESS"
    if process and req.processMode is None:
        raise ApiException(ErrorCode.INVALID_VALUE, "processMode is required when handlingMode is PROCESS")
    if not process and req.processMode is not None:
        raise ApiException(ErrorCode.INVALID_VALUE, "processMode is allowed only when handlingMode is PROCESS")
    if req.autoOutcome is not None and req.processMode != "AUTO":
        raise ApiException(ErrorCode.INVALID_VALUE, "autoOutcome is allowed only when processMode is AUTO")
    if req.groupId is not None and not db.scalar(
            conn, "SELECT COUNT(*) FROM dbo.device_groups WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND deleted_at IS NULL",
            t=tenant_id, id=req.groupId):
        raise ApiException(ErrorCode.INVALID_REFERENCE, "groupId does not exist")
    ids = list(dict.fromkeys(req.alarmTypeIds))
    m, p = in_clause("a", ids)
    if int(db.scalar(conn, f"SELECT COUNT(*) FROM dbo.alarm_types WHERE id IN ({m})", **p) or 0) != len(ids):
        raise ApiException(ErrorCode.INVALID_REFERENCE, "Some alarmTypeIds do not exist")
    return ids


def _values(req: RuleRequest) -> dict:
    return {"name": req.name.strip(), "mode": req.handlingMode, "pm": req.processMode, "ao": req.autoOutcome,
            "popup": int(req.popupEnabled is None or req.popupEnabled), "notify": int(req.notifyEnabled is None or req.notifyEnabled),
            "sound": int(req.soundEnabled is None or req.soundEnabled), "gid": req.groupId,
            "prio": 100 if req.priority is None else req.priority, "en": int(req.enabled is None or req.enabled)}


def _replace_types(conn, rid: int, ids: list[int]) -> None:
    db.execute(conn, "DELETE FROM dbo.alarm_rule_types WHERE rule_id = :i", i=rid)
    for t in ids:
        db.execute(conn, "INSERT INTO dbo.alarm_rule_types (rule_id, alarm_type_id) VALUES (:i, :t)", i=rid, t=t)


def _summary(req: RuleRequest) -> dict:
    return {"name": req.name, "handlingMode": req.handlingMode, "alarmTypeIds": req.alarmTypeIds}


@router.post("")
def create_rule(req: RuleRequest, me: AuthPrincipal = Depends(require("alarm.rule.create"))):
    t = me.require_tenant()
    with db.transaction() as c:
        ids = _validate(c, t, req)
        now = times.to_db(times.now())
        v = _values(req)
        rid = db.insert_returning_id(c, "alarm_rules", {
            "tenant_id": t, "name": v["name"], "handling_mode": v["mode"], "process_mode": v["pm"],
            "auto_outcome": v["ao"], "popup_enabled": v["popup"], "notify_enabled": v["notify"],
            "sound_enabled": v["sound"], "group_id": v["gid"], "priority": v["prio"], "enabled": v["en"],
            "created_at": now, "updated_at": now})
        _replace_types(c, rid, ids)
        audit.record(c, t, me.user_id, "ALARM_RULE_CREATE", "ALARM_RULE", rid, None, _summary(req))
        return envelope.created(_dto(_get(c, t, rid), _types(c, t, [rid]).get(rid, [])))


@router.put("/{rid}")
def update_rule(rid: int, req: RuleRequest, me: AuthPrincipal = Depends(require("alarm.rule.update"))):
    with db.transaction() as c:
        before = _get(c, me.tenant_id, rid)
        t = before["tenant_id"]
        ids = _validate(c, t, req)
        db.execute(c, "UPDATE dbo.alarm_rules SET name = :name, handling_mode = :mode, process_mode = :pm, "
                      "auto_outcome = :ao, popup_enabled = :popup, notify_enabled = :notify, sound_enabled = :sound, "
                      "group_id = :gid, priority = :prio, enabled = :en, updated_at = :now WHERE id = :id",
                   id=rid, now=times.to_db(times.now()), **_values(req))
        _replace_types(c, rid, ids)
        audit.record(c, t, me.user_id, "ALARM_RULE_UPDATE", "ALARM_RULE", rid,
                     {"name": before["name"], "handlingMode": before["handling_mode"]}, _summary(req))
        return envelope.ok(_dto(_get(c, t, rid), _types(c, t, [rid]).get(rid, [])))


@router.delete("/{rid}")
def delete_rule(rid: int, me: AuthPrincipal = Depends(require("alarm.rule.delete"))):
    with db.transaction() as c:
        before = _get(c, me.tenant_id, rid)
        db.execute(c, "DELETE FROM dbo.alarm_rule_types WHERE rule_id = :i", i=rid)   # explicit: SQLite test DB has no FK cascade
        db.execute(c, "DELETE FROM dbo.alarm_rules WHERE id = :id", id=rid)
        audit.record(c, before["tenant_id"], me.user_id, "ALARM_RULE_DELETE", "ALARM_RULE", rid,
                     {"name": before["name"], "handlingMode": before["handling_mode"]}, None)
    return envelope.ok(None)
