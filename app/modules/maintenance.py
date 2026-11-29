"""Maintenance reminders (/api/v1/maintenance-reminders) and upcoming due dates incl. device-level dates."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import db
from ..common import audit, envelope, paging, times
from ..common.errors import ApiException, ErrorCode
from ..security.deps import require
from ..security.principal import AuthPrincipal
from .drivers import to_date

router = APIRouter(prefix="/api/v1/maintenance-reminders", tags=["maintenance"])
OPEN = ("OPEN", "NOTIFIED")
TYPES = r"^(INSURANCE|SERVICE|MILEAGE|SERVICE_EXPIRY)$"
SELECT = ("SELECT m.id, m.device_id, d.name AS device_name, d.terminal_no, m.reminder_type, m.due_date, m.due_mileage_km, "
          "s.mileage_km AS current_mileage, m.status, m.notified_at, m.completed_at, m.created_at "
          "FROM dbo.maintenance_reminders m JOIN dbo.devices d ON d.id = m.device_id "
          "LEFT JOIN dbo.device_latest_state s ON s.device_id = m.device_id")


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


def _dec(v):
    return None if v is None else Decimal(str(v))


def _dto(r: dict) -> dict:
    due = to_date(r["due_date"])
    due_km, cur = _dec(r["due_mileage_km"]), _dec(r["current_mileage"])
    days = None if due is None else (due - times.today_utc()).days
    km_left = None if due_km is None or cur is None else due_km - cur
    overdue = r["status"] in OPEN and ((days is not None and days < 0) or (km_left is not None and km_left < 0))
    return {"id": r["id"], "deviceId": r["device_id"], "deviceName": r["device_name"], "terminalNo": r["terminal_no"],
            "reminderType": r["reminder_type"], "dueDate": due, "dueMileageKm": due_km, "currentMileageKm": cur,
            "status": r["status"], "daysLeft": days, "kmLeft": km_left, "overdue": overdue,
            "notifiedAt": _f(r["notified_at"]), "completedAt": _f(r["completed_at"]), "createdAt": _f(r["created_at"])}


class ReminderRequest(BaseModel):
    deviceId: int
    reminderType: str = Field(pattern=TYPES)
    dueDate: dt.date | None = None
    dueMileageKm: Decimal | None = Field(None, ge=0, max_digits=12, decimal_places=1)


def _validate(conn, tenant_id, req: ReminderRequest):
    if not db.one(conn, "SELECT id FROM dbo.devices WHERE (:t = 0 OR tenant_id = :t) AND id = :i AND deleted_at IS NULL",
                  t=tenant_id, i=req.deviceId):
        raise ApiException(ErrorCode.INVALID_REFERENCE, "deviceId does not exist")
    if req.dueDate is None and req.dueMileageKm is None:
        raise ApiException(ErrorCode.INVALID_VALUE, "dueDate or dueMileageKm is required")
    if req.reminderType == "MILEAGE" and req.dueMileageKm is None:
        raise ApiException(ErrorCode.INVALID_VALUE, "dueMileageKm is required for MILEAGE reminders")


def _get(conn, tenant_id, rid) -> dict:
    r = db.one(conn, SELECT + " WHERE (:t = 0 OR m.tenant_id = :t) AND m.id = :id", t=tenant_id, id=rid)
    if not r:
        raise ApiException.not_found("Maintenance reminder")
    return _dto(r)


@router.get("")
def list_reminders(status: str | None = Query(None, pattern=r"^(OPEN|NOTIFIED|DONE|CANCELLED)$"),
                   deviceId: int | None = None, type: str | None = Query(None, pattern=TYPES),
                   pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
                   me: AuthPrincipal = Depends(require("maintenance.read"))):
    where = (" WHERE (:t = 0 OR m.tenant_id = :t) AND d.deleted_at IS NULL AND (:st IS NULL OR m.status = :st) "
             "AND (:dev IS NULL OR m.device_id = :dev) AND (:ty IS NULL OR m.reminder_type = :ty)")
    p = {"t": me.tenant_id, "st": status, "dev": deviceId, "ty": type}
    with db.read_only() as c:
        total = int(db.scalar(c, "SELECT COUNT(*) FROM dbo.maintenance_reminders m JOIN dbo.devices d ON d.id = m.device_id"
                              + where, **p) or 0)
        rows = db.rows(c, SELECT + where + " " + db.page_clause(
            c.dialect.name, "CASE WHEN m.due_date IS NULL THEN 1 ELSE 0 END, m.due_date, m.id",
            paging.offset(pageNumber, pageSize), pageSize), **p)
    return envelope.page([_dto(r) for r in rows], total)


@router.get("/upcoming")
def upcoming(withinDays: int = Query(30, ge=0, le=366), withinKm: int = Query(500, ge=0, le=100000),
             deviceId: int | None = None, me: AuthPrincipal = Depends(require("maintenance.read"))):
    today = times.today_utc()
    limit = today + dt.timedelta(days=withinDays)
    out: list[dict] = []
    with db.read_only() as c:
        rows = db.rows(c, SELECT + " WHERE (:t = 0 OR m.tenant_id = :t) AND d.deleted_at IS NULL "
                                   "AND m.status IN ('OPEN','NOTIFIED') AND (:dev IS NULL OR m.device_id = :dev) "
                                   "AND ((m.due_date IS NOT NULL AND m.due_date <= :lim) OR (m.due_mileage_km IS NOT NULL "
                                   "AND s.mileage_km IS NOT NULL AND m.due_mileage_km - s.mileage_km <= :km))",
                       t=me.tenant_id, dev=deviceId, lim=limit, km=withinKm)
        for r in map(_dto, rows):
            out.append({"source": "REMINDER", "reminderId": r["id"], "deviceId": r["deviceId"],
                        "deviceName": r["deviceName"], "terminalNo": r["terminalNo"], "kind": r["reminderType"],
                        "dueDate": r["dueDate"], "dueMileageKm": r["dueMileageKm"], "kmLeft": r["kmLeft"],
                        "daysLeft": r["daysLeft"], "overdue": r["overdue"]})
        until = times.utc_day_start(limit) + dt.timedelta(days=1)
        devs = db.rows(c, "SELECT id, name, terminal_no, expires_at, insurance_due_at, maintenance_due_at FROM dbo.devices "
                          "WHERE (:t = 0 OR tenant_id = :t) AND deleted_at IS NULL AND (:dev IS NULL OR id = :dev) "
                          "AND (expires_at < :u OR insurance_due_at < :u OR maintenance_due_at < :u)",
                       t=me.tenant_id, dev=deviceId, u=times.to_db(until))
    for r in devs:
        for col, kind in (("expires_at", "SERVICE_EXPIRY"), ("insurance_due_at", "INSURANCE"),
                          ("maintenance_due_at", "MAINTENANCE")):
            at = times.as_utc(r[col])
            if at is None or not at < until:
                continue
            days = (at.date() - today).days
            out.append({"source": "DEVICE", "reminderId": None, "deviceId": r["id"], "deviceName": r["name"],
                        "terminalNo": r["terminal_no"], "kind": kind, "dueDate": at.date(), "dueMileageKm": None,
                        "kmLeft": None, "daysLeft": days, "overdue": days < 0})
    out.sort(key=lambda u: (u["daysLeft"] if u["daysLeft"] is not None else 2 ** 62, (u["deviceName"] or "￿").lower()))
    return envelope.listing(out)


@router.get("/{rid}")
def get_reminder(rid: int, me: AuthPrincipal = Depends(require("maintenance.read"))):
    with db.read_only() as c:
        return envelope.ok(_get(c, me.tenant_id, rid))


@router.post("")
def create(body: ReminderRequest, me: AuthPrincipal = Depends(require("maintenance.create"))):
    t = me.require_tenant()
    with db.transaction() as c:
        _validate(c, t, body)
        rid = db.insert_returning_id(c, "maintenance_reminders", {
            "tenant_id": t, "device_id": body.deviceId, "reminder_type": body.reminderType, "due_date": body.dueDate,
            "due_mileage_km": body.dueMileageKm, "status": "OPEN", "created_at": times.to_db(times.now())})
        audit.record(c, t, me.user_id, "MAINTENANCE_CREATE", "MAINTENANCE_REMINDER", rid, None,
                     {"deviceId": body.deviceId, "type": body.reminderType})
        return envelope.created(_get(c, t, rid))


@router.put("/{rid}")
def update(rid: int, body: ReminderRequest, me: AuthPrincipal = Depends(require("maintenance.update"))):
    with db.transaction() as c:
        before = _get(c, me.tenant_id, rid)
        if before["status"] not in OPEN:
            raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, f"A reminder that is {before['status']} cannot be edited")
        _validate(c, me.tenant_id, body)
        db.execute(c, "UPDATE dbo.maintenance_reminders SET device_id = :dev, reminder_type = :ty, due_date = :dd, "
                      "due_mileage_km = :km, status = 'OPEN', notified_at = NULL WHERE (:t = 0 OR tenant_id = :t) AND id = :id",
                   dev=body.deviceId, ty=body.reminderType, dd=body.dueDate, km=body.dueMileageKm, t=me.tenant_id, id=rid)
        audit.record(c, me.tenant_id_or_none(), me.user_id, "MAINTENANCE_UPDATE", "MAINTENANCE_REMINDER", rid,
                     {"type": before["reminderType"]}, {"type": body.reminderType})
        return envelope.ok(_get(c, me.tenant_id, rid))


def _close(me: AuthPrincipal, rid: int, done: bool):
    to = "DONE" if done else "CANCELLED"
    with db.transaction() as c:
        before = _get(c, me.tenant_id, rid)
        n = db.execute(c, "UPDATE dbo.maintenance_reminders SET status = :to, completed_at = :now "
                          "WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND status IN ('OPEN','NOTIFIED')",
                       to=to, now=times.to_db(times.now()) if done else None, t=me.tenant_id, id=rid)
        if n == 0:
            raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, f"The reminder is {before['status']}")
        audit.record(c, me.tenant_id_or_none(), me.user_id, "MAINTENANCE_" + to, "MAINTENANCE_REMINDER", rid,
                     {"status": before["status"]}, {"status": to})
        return envelope.ok(_get(c, me.tenant_id, rid))


@router.post("/{rid}/complete")
def complete(rid: int, me: AuthPrincipal = Depends(require("maintenance.update"))):
    return _close(me, rid, True)


@router.post("/{rid}/cancel")
def cancel(rid: int, me: AuthPrincipal = Depends(require("maintenance.update"))):
    return _close(me, rid, False)
