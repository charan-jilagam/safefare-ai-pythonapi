"""Workforce: leave requests, shifts, readiness checklists, driver availability (/api/v1/leave-requests, ...).

The shift / checklist / cancel-leave functions are also used by the driver app (`driverapp.py`)."""
from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import db
from ..common import audit, envelope, paging, ranges, times
from ..common.errors import ApiException, ErrorCode
from ..common.util import blank_to_none
from ..security.deps import require
from ..security.principal import AuthPrincipal
from . import drivers, notifications

router = APIRouter(prefix="/api/v1", tags=["workforce"])
MAX_LEAVE_DAYS = 60
MAX_SHIFT_RANGE = dt.timedelta(days=92)
LEAVE_TYPES = r"^(CASUAL|SICK|ANNUAL|UNPAID|OTHER)$"
CHECKLIST = [
    ("FIT_TO_DRIVE", "I am rested, fit to drive and not under the influence", "DRIVER", True),
    ("LICENCE_CARRIED", "Driving licence carried", "DRIVER", True),
    ("TYRES", "Tyres inflated, no visible damage", "VEHICLE", True),
    ("BRAKES", "Brakes working", "VEHICLE", True),
    ("LIGHTS", "Head, brake and indicator lights working", "VEHICLE", True),
    ("MIRRORS_WIPERS", "Mirrors and wipers clean and working", "VEHICLE", False),
    ("FUEL", "Enough fuel / charge for the trip", "VEHICLE", False),
    ("CAMERA_DEVICE", "Dashcam / tracking device powered and unobstructed", "SAFETY", True),
    ("FIRST_AID", "First-aid kit present", "SAFETY", False),
    ("FIRE_EXTINGUISHER", "Fire extinguisher present and charged", "SAFETY", False),
    ("DOCUMENTS", "Vehicle registration, insurance and permits on board", "DOCUMENTS", False),
    ("CLEANLINESS", "Passenger area clean, seat belts working", "VEHICLE", False),
]
LEAVE_SELECT = ("SELECT l.id, l.driver_id, r.name AS driver_name, r.user_id AS driver_user_id, l.leave_type, l.start_date, "
                "l.end_date, l.reason, l.status, l.requested_by, l.decided_by, u.display_name AS decided_by_name, "
                "l.decided_at, l.decision_note, l.created_at FROM dbo.driver_leave_requests l "
                "JOIN dbo.drivers r ON r.id = l.driver_id LEFT JOIN dbo.users u ON u.id = l.decided_by")
SHIFT_SELECT = ("SELECT s.id, s.driver_id, r.name AS driver_name, s.device_id, d.name AS device_name, s.started_at, s.ended_at, "
                "s.start_lat, s.start_lon, s.end_lat, s.end_lon, s.start_odometer_km, s.end_odometer_km, s.note "
                "FROM dbo.driver_shifts s JOIN dbo.drivers r ON r.id = s.driver_id LEFT JOIN dbo.devices d ON d.id = s.device_id")
CHECK_SELECT = ("SELECT c.id, c.driver_id, r.name AS driver_name, c.device_id, d.name AS device_name, c.dispatch_id, c.shift_id, "
                "c.items, c.all_passed, c.failed_count, c.note, c.submitted_at FROM dbo.driver_checklists c "
                "JOIN dbo.drivers r ON r.id = c.driver_id LEFT JOIN dbo.devices d ON d.id = c.device_id")


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


def _dec(v):
    return None if v is None else Decimal(str(v))


def active_driver(conn, tenant_id: int, driver_id: int) -> dict:
    r = db.one(conn, drivers.COLUMNS + " WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND deleted_at IS NULL",
               t=tenant_id, id=driver_id)
    if not r or r["status"] != "ACTIVE":
        raise ApiException(ErrorCode.INVALID_REFERENCE, "Unknown or inactive driver")
    return r


# ---- leave ------------------------------------------------------------------------------------------------------
def dispatches_on_days(conn, tenant_id, driver_id, frm: dt.date, to: dt.date) -> list[int]:
    rows = db.rows(conn, "SELECT id FROM dbo.dispatches WHERE (:t = 0 OR tenant_id = :t) AND driver_id = :d "
                         "AND status IN ('ASSIGNED','ACCEPTED','IN_PROGRESS') AND scheduled_start < :e AND scheduled_end > :s "
                         "ORDER BY scheduled_start", t=tenant_id, d=driver_id,
                   s=times.utc_day_start(frm), e=times.utc_day_start(to + dt.timedelta(days=1)))
    return [r["id"] for r in rows]


def leave_dto(conn, tenant_id: int, r: dict) -> dict:
    start, end = drivers.to_date(r["start_date"]), drivers.to_date(r["end_date"])
    affected = dispatches_on_days(conn, tenant_id, r["driver_id"], start, end) if r["status"] in ("PENDING", "APPROVED") else []
    return {"id": r["id"], "driverId": r["driver_id"], "driverName": r["driver_name"], "leaveType": r["leave_type"],
            "startDate": start, "endDate": end, "days": (end - start).days + 1, "reason": r["reason"],
            "status": r["status"], "requestedBy": r["requested_by"], "decidedBy": r["decided_by"],
            "decidedByName": r["decided_by_name"], "decidedAt": _f(r["decided_at"]), "decisionNote": r["decision_note"],
            "createdAt": _f(r["created_at"]), "affectedDispatchIds": affected}


def load_leave(conn, tenant_id, lid) -> dict:
    r = db.one(conn, LEAVE_SELECT + " WHERE (:t = 0 OR l.tenant_id = :t) AND l.id = :id", t=tenant_id, id=lid)
    if not r:
        raise ApiException.not_found("Leave request")
    return r


class LeaveRequest(BaseModel):
    driverId: int | None = None
    leaveType: str = Field(pattern=LEAVE_TYPES)
    startDate: dt.date
    endDate: dt.date
    reason: str | None = Field(None, max_length=500)


class DecisionRequest(BaseModel):
    note: str | None = Field(None, max_length=500)


def request_leave(conn, actor: AuthPrincipal, tenant_id: int, driver_id: int, req: LeaveRequest) -> dict:
    active_driver(conn, tenant_id, driver_id)
    if req.endDate < req.startDate:
        raise ApiException(ErrorCode.INVALID_VALUE, "endDate must not be before startDate")
    if (req.endDate - req.startDate).days + 1 > MAX_LEAVE_DAYS:
        raise ApiException(ErrorCode.INVALID_VALUE, f"A leave request may cover at most {MAX_LEAVE_DAYS} days")
    if req.endDate < times.today_utc():
        raise ApiException(ErrorCode.INVALID_VALUE, "Leave cannot end in the past")
    if db.scalar(conn, "SELECT COUNT(*) FROM dbo.driver_leave_requests WHERE (:t = 0 OR tenant_id = :t) AND driver_id = :d "
                       "AND status IN ('PENDING','APPROVED') AND start_date <= :e AND end_date >= :s",
                 t=tenant_id, d=driver_id, s=req.startDate, e=req.endDate):
        raise ApiException(ErrorCode.DUPLICATE, "A pending or approved leave already covers part of these dates")
    now = times.to_db(times.now())
    lid = db.insert_returning_id(conn, "driver_leave_requests", {
        "tenant_id": tenant_id, "driver_id": driver_id, "leave_type": req.leaveType, "start_date": req.startDate,
        "end_date": req.endDate, "reason": blank_to_none(req.reason), "status": "PENDING", "requested_by": actor.user_id,
        "created_at": now, "updated_at": now})
    audit.record(conn, tenant_id, actor.user_id, "LEAVE_REQUEST", "DRIVER", driver_id, None,
                 {"leaveId": lid, "from": req.startDate.isoformat(), "to": req.endDate.isoformat()})
    return leave_dto(conn, tenant_id, load_leave(conn, tenant_id, lid))


def _decide_sql(conn, tenant_id, lid, from_: tuple, to: str, decided_by, note) -> bool:
    marks = ", ".join(f":f{i}" for i in range(len(from_)))
    params = {f"f{i}": s for i, s in enumerate(from_)}
    now = times.to_db(times.now())
    return db.execute(conn, "UPDATE dbo.driver_leave_requests SET status = :to, decided_by = COALESCE(:by, decided_by), "
                            "decided_at = :now, decision_note = COALESCE(:note, decision_note), updated_at = :now "
                            f"WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND status IN ({marks})",
                      t=tenant_id, id=lid, to=to, by=decided_by, note=(note or None) and note[:500], now=now,
                      **params) > 0


def _decide(conn, actor, lid, to: str, note):
    l = load_leave(conn, actor.tenant_id, lid)
    tenant = l_tenant(conn, lid)
    if not _decide_sql(conn, tenant, lid, ("PENDING",), to, actor.user_id, blank_to_none(note)):
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, f"The leave request is {l['status']}")
    notifications.notify(conn, tenant, l["driver_user_id"], notifications.TYPE_LEAVE, 3,
                         f"Leave {to.lower()}: {drivers.to_date(l['start_date'])} to {drivers.to_date(l['end_date'])}",
                         note, "LEAVE", lid)
    audit.record(conn, tenant, actor.user_id, f"LEAVE_{to}", "DRIVER", l["driver_id"], {"status": l["status"]},
                 {"status": to, "leaveId": lid})
    return leave_dto(conn, tenant, load_leave(conn, tenant, lid))


def l_tenant(conn, lid) -> int:
    return db.scalar(conn, "SELECT tenant_id FROM dbo.driver_leave_requests WHERE id = :id", id=lid)


def cancel_leave(conn, actor: AuthPrincipal, tenant_id: int, driver_id: int, lid: int) -> dict:
    l = load_leave(conn, tenant_id, lid)
    if l["driver_id"] != driver_id:
        raise ApiException.not_found("Leave request")
    if l["status"] == "APPROVED" and not drivers.to_date(l["start_date"]) > times.today_utc():
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "Approved leave that has started cannot be cancelled")
    if not _decide_sql(conn, tenant_id, lid, ("PENDING", "APPROVED"), "CANCELLED", None, None):
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, f"The leave request is {l['status']}")
    if l["decided_by"] is not None:
        notifications.notify(conn, tenant_id, l["decided_by"], notifications.TYPE_LEAVE, 4,
                             f"Leave cancelled: {l['driver_name']}",
                             f"{drivers.to_date(l['start_date'])} to {drivers.to_date(l['end_date'])}", "LEAVE", lid)
    audit.record(conn, tenant_id, actor.user_id, "LEAVE_CANCEL", "DRIVER", driver_id, {"status": l["status"]},
                 {"status": "CANCELLED", "leaveId": lid})
    return leave_dto(conn, tenant_id, load_leave(conn, tenant_id, lid))


@router.get("/leave-requests")
def list_leave(status: str | None = Query(None, pattern=r"^(PENDING|APPROVED|REJECTED|CANCELLED)$"),
               driverId: int | None = None, frm: dt.date | None = Query(None, alias="from"), to: dt.date | None = None,
               pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
               me: AuthPrincipal = Depends(require("workforce.read"))):
    where = (" WHERE (:t = 0 OR l.tenant_id = :t) AND (:st IS NULL OR l.status = :st) AND (:d IS NULL OR l.driver_id = :d) "
             "AND (:f IS NULL OR l.end_date >= :f) AND (:to IS NULL OR l.start_date <= :to)")
    p = {"t": me.tenant_id, "st": status, "d": driverId, "f": frm, "to": to}
    with db.read_only() as c:
        total = int(db.scalar(c, "SELECT COUNT(*) FROM dbo.driver_leave_requests l" + where, **p) or 0)
        rows = db.rows(c, LEAVE_SELECT + where + " " + db.page_clause(c.dialect.name, "l.start_date DESC, l.id DESC",
                                                                      paging.offset(pageNumber, pageSize), pageSize), **p)
        return envelope.page([leave_dto(c, me.tenant_id, r) for r in rows], total)


@router.post("/leave-requests")
def create_leave(body: LeaveRequest, me: AuthPrincipal = Depends(require("workforce.create"))):
    if body.driverId is None:
        raise ApiException(ErrorCode.VALIDATION_FAILED, "driverId is required")
    t = me.require_tenant()
    with db.transaction() as c:
        return envelope.created(request_leave(c, me, t, body.driverId, body))


@router.post("/leave-requests/{lid}/approve")
def approve_leave(lid: int, body: DecisionRequest | None = None, me: AuthPrincipal = Depends(require("workforce.update"))):
    with db.transaction() as c:
        return envelope.ok(_decide(c, me, lid, "APPROVED", body.note if body else None))


@router.post("/leave-requests/{lid}/reject")
def reject_leave(lid: int, body: DecisionRequest | None = None, me: AuthPrincipal = Depends(require("workforce.update"))):
    with db.transaction() as c:
        return envelope.ok(_decide(c, me, lid, "REJECTED", body.note if body else None))


# ---- availability -----------------------------------------------------------------------------------------------
def availability_overview(conn, tenant_id: int, date: dt.date | None) -> dict:
    today = times.today_utc()
    day = date or today
    is_today = day == today
    now = times.now()
    day_start = times.utc_day_start(day)
    day_end = day_start + dt.timedelta(days=1)
    drv = db.rows(conn, "SELECT id, name, phone FROM dbo.drivers WHERE (:t = 0 OR tenant_id = :t) AND deleted_at IS NULL "
                        "AND status = 'ACTIVE' ORDER BY name, id", t=tenant_id)
    leaves = db.rows(conn, "SELECT id, driver_id, leave_type, status FROM dbo.driver_leave_requests "
                           "WHERE (:t = 0 OR tenant_id = :t) AND status IN ('PENDING','APPROVED') AND start_date <= :d "
                           "AND end_date >= :d ORDER BY id", t=tenant_id, d=day)
    shifts = {r["driver_id"] for r in db.rows(conn, "SELECT driver_id FROM dbo.driver_shifts WHERE (:t = 0 OR tenant_id = :t) "
                                                    "AND ended_at IS NULL", t=tenant_id)}
    disp = db.rows(conn, "SELECT driver_id, status, scheduled_start, scheduled_end FROM dbo.dispatches "
                         "WHERE (:t = 0 OR tenant_id = :t) AND status IN ('ASSIGNED','ACCEPTED','IN_PROGRESS')", t=tenant_id)
    week_end = now + dt.timedelta(days=7)
    out = []
    for r in drv:
        d_id = r["id"]
        approved = next((l for l in leaves if l["driver_id"] == d_id and l["status"] == "APPROVED"), None)
        pending = any(l["driver_id"] == d_id and l["status"] == "PENDING" for l in leaves)
        mine = [x for x in disp if x["driver_id"] == d_id]
        on_day = [x for x in mine if times.to_db(x["scheduled_start"]) < times.to_db(day_end)
                  and times.to_db(x["scheduled_end"]) > times.to_db(day_start)]
        seconds = sum((times.to_db(x["scheduled_end"]) - times.to_db(x["scheduled_start"])).total_seconds() for x in on_day)
        on_trip = is_today and any(x["status"] == "IN_PROGRESS" for x in mine)
        on_shift = is_today and d_id in shifts
        upcoming = sum(1 for x in mine if x["status"] in ("ASSIGNED", "ACCEPTED")
                       and times.to_db(now) <= times.to_db(x["scheduled_start"]) < times.to_db(week_end))
        status = ("ON_LEAVE" if approved else "ON_TRIP" if on_trip else "ON_SHIFT" if on_shift
                  else "ASSIGNED" if on_day else "AVAILABLE")
        out.append({"driverId": d_id, "name": r["name"], "phone": r["phone"], "status": status,
                    "leaveType": approved["leave_type"] if approved else None, "pendingLeave": pending,
                    "onShift": on_shift, "dispatchesOnDay": len(on_day), "scheduledHours": round(seconds / 360.0) / 10.0,
                    "upcomingDispatches": upcoming})
    counts = {s: sum(1 for a in out if a["status"] == s) for s in ("AVAILABLE", "ASSIGNED", "ON_SHIFT", "ON_TRIP", "ON_LEAVE")}
    counts["TOTAL"] = len(out)
    return {"date": day, "counts": counts, "drivers": out}


@router.get("/drivers/availability")
def availability(date: dt.date | None = None, me: AuthPrincipal = Depends(require("workforce.read"))):
    with db.read_only() as c:
        return envelope.ok(availability_overview(c, me.tenant_id, date))


# ---- shifts -----------------------------------------------------------------------------------------------------
def shift_dto(r: dict) -> dict:
    start = times.as_utc(r["started_at"])
    end = times.as_utc(r["ended_at"]) if r["ended_at"] is not None else times.now()
    s_odo, e_odo = _dec(r["start_odometer_km"]), _dec(r["end_odometer_km"])
    return {"id": r["id"], "driverId": r["driver_id"], "driverName": r["driver_name"], "deviceId": r["device_id"],
            "deviceName": r["device_name"], "startedAt": _f(r["started_at"]), "endedAt": _f(r["ended_at"]),
            "open": r["ended_at"] is None, "durationSeconds": int((end - start).total_seconds()),
            "startLat": r["start_lat"], "startLon": r["start_lon"], "endLat": r["end_lat"], "endLon": r["end_lon"],
            "startOdometerKm": s_odo, "endOdometerKm": e_odo,
            "distanceKm": e_odo - s_odo if s_odo is not None and e_odo is not None else None, "note": r["note"]}


def open_shift(conn, tenant_id, driver_id) -> dict | None:
    return db.one(conn, SHIFT_SELECT + " WHERE (:t = 0 OR s.tenant_id = :t) AND s.driver_id = :d AND s.ended_at IS NULL",
                  t=tenant_id, d=driver_id)


def load_shift(conn, tenant_id, sid) -> dict:
    return db.one(conn, SHIFT_SELECT + " WHERE (:t = 0 OR s.tenant_id = :t) AND s.id = :id", t=tenant_id, id=sid)


class ShiftStartRequest(BaseModel):
    deviceId: int | None = None
    lat: float | None = Field(None, ge=-90, le=90)
    lon: float | None = Field(None, ge=-180, le=180)
    odometerKm: Decimal | None = Field(None, ge=0)
    note: str | None = Field(None, max_length=500)


class ShiftEndRequest(BaseModel):
    lat: float | None = Field(None, ge=-90, le=90)
    lon: float | None = Field(None, ge=-180, le=180)
    odometerKm: Decimal | None = Field(None, ge=0)
    note: str | None = Field(None, max_length=500)


def _device_ok(conn, tenant_id, device_id):
    if not db.one(conn, "SELECT id FROM dbo.devices WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND deleted_at IS NULL",
                  t=tenant_id, id=device_id):
        raise ApiException.not_found("Device")


def start_shift(conn, actor, tenant_id: int, driver_id: int, req: ShiftStartRequest) -> dict:
    active_driver(conn, tenant_id, driver_id)
    if open_shift(conn, tenant_id, driver_id):
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "A shift is already in progress; end it first")
    now = times.now()
    device_id = req.deviceId
    if device_id is None:
        cur = drivers.current_of_driver(conn, tenant_id, driver_id, now)
        device_id = cur["device_id"] if cur else None
    if device_id is not None:
        _device_ok(conn, tenant_id, device_id)
    sid = db.insert_returning_id(conn, "driver_shifts", {
        "tenant_id": tenant_id, "driver_id": driver_id, "device_id": device_id, "started_at": times.to_db(now),
        "start_lat": req.lat, "start_lon": req.lon, "start_odometer_km": req.odometerKm, "note": blank_to_none(req.note)})
    audit.record(conn, tenant_id, actor.user_id, "SHIFT_START", "DRIVER", driver_id, None, {"shiftId": sid})
    return shift_dto(load_shift(conn, tenant_id, sid))


def end_shift(conn, actor, tenant_id: int, driver_id: int, req: ShiftEndRequest) -> dict:
    cur = open_shift(conn, tenant_id, driver_id)
    if not cur:
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "No shift in progress")
    start_odo = _dec(cur["start_odometer_km"])
    if req.odometerKm is not None and start_odo is not None and req.odometerKm < start_odo:
        raise ApiException(ErrorCode.INVALID_VALUE, "odometerKm must not be below the shift start reading")
    n = db.execute(conn, "UPDATE dbo.driver_shifts SET ended_at = :at, end_lat = :lat, end_lon = :lon, "
                         "end_odometer_km = :odo, note = COALESCE(:note, note) WHERE (:t = 0 OR tenant_id = :t) "
                         "AND id = :id AND ended_at IS NULL", t=tenant_id, id=cur["id"], at=times.to_db(times.now()),
                   lat=req.lat, lon=req.lon, odo=req.odometerKm, note=blank_to_none(req.note))
    if not n:
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "The shift has already ended")
    audit.record(conn, tenant_id, actor.user_id, "SHIFT_END", "DRIVER", driver_id, None, {"shiftId": cur["id"]})
    return shift_dto(load_shift(conn, tenant_id, cur["id"]))


def search_shifts(conn, tenant_id, driver_id, rng, page_number, page_size):
    where = (" WHERE (:t = 0 OR s.tenant_id = :t) AND (:d IS NULL OR s.driver_id = :d) AND s.started_at >= :f "
             "AND s.started_at < :to")
    p = {"t": tenant_id, "d": driver_id, "f": times.to_db(rng.start), "to": times.to_db(rng.end)}
    total = int(db.scalar(conn, "SELECT COUNT(*) FROM dbo.driver_shifts s" + where, **p) or 0)
    rows = db.rows(conn, SHIFT_SELECT + where + " " + db.page_clause(conn.dialect.name, "s.started_at DESC, s.id DESC",
                                                                     paging.offset(page_number, page_size), page_size), **p)
    return [shift_dto(r) for r in rows], total


def working_hours(conn, tenant_id: int, driver_id: int, frm, to) -> dict:
    rng = ranges.of(frm, to, dt.timedelta(days=7), MAX_SHIFT_RANGE)
    shifts, _ = search_shifts(conn, tenant_id, driver_id, rng, 1, 500)
    total = sum(s["durationSeconds"] for s in shifts)
    longest = max((s["durationSeconds"] for s in shifts), default=0)
    cur = open_shift(conn, tenant_id, driver_id)
    return {"summary": {"from": _f(rng.start), "to": _f(rng.end), "shiftCount": len(shifts), "totalSeconds": total,
                        "totalHours": round(total / 36.0) / 100.0, "averageSeconds": total // len(shifts) if shifts else 0,
                        "longestSeconds": longest},
            "current": shift_dto(cur) if cur else None, "shifts": shifts}


@router.get("/shifts")
def list_shifts(driverId: int | None = None, frm: dt.datetime | None = Query(None, alias="from"),
                to: dt.datetime | None = None, pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
                me: AuthPrincipal = Depends(require("workforce.read"))):
    rng = ranges.of(frm, to, dt.timedelta(days=7), MAX_SHIFT_RANGE)
    with db.read_only() as c:
        items, total = search_shifts(c, me.tenant_id, driverId, rng, pageNumber, pageSize)
    return envelope.page(items, total)


# ---- checklists -------------------------------------------------------------------------------------------------
class ItemResult(BaseModel):
    key: str = Field(min_length=1)
    passed: bool
    note: str | None = Field(None, max_length=300)


class ChecklistRequest(BaseModel):
    deviceId: int | None = None
    dispatchId: int | None = None
    items: list[ItemResult] = Field(min_length=1)
    note: str | None = Field(None, max_length=500)


def checklist_dto(r: dict) -> dict:
    try:
        items = json.loads(r["items"]) if r["items"] else []
    except ValueError:
        items = []
    critical = any(i.get("critical") and not i.get("passed", True) for i in items)
    return {"id": r["id"], "driverId": r["driver_id"], "driverName": r["driver_name"], "deviceId": r["device_id"],
            "deviceName": r["device_name"], "dispatchId": r["dispatch_id"], "shiftId": r["shift_id"],
            "allPassed": bool(r["all_passed"]), "failedCount": int(r["failed_count"] or 0), "criticalFailed": critical,
            "items": items, "note": r["note"], "submittedAt": _f(r["submitted_at"])}


def submit_checklist(conn, actor, tenant_id: int, driver_id: int, req: ChecklistRequest) -> dict:
    active_driver(conn, tenant_id, driver_id)
    template = {k: (label, cat, crit) for k, label, cat, crit in CHECKLIST}
    seen: set[str] = set()
    for it in req.items:
        if it.key not in template:
            raise ApiException(ErrorCode.INVALID_VALUE, f"Unknown checklist item {it.key}")
        if it.key in seen:
            raise ApiException(ErrorCode.INVALID_VALUE, f"Checklist item {it.key} is answered twice")
        seen.add(it.key)
    missing = [k for k in template if k not in seen]
    if missing:
        raise ApiException(ErrorCode.INVALID_VALUE, "Missing checklist items: " + ", ".join(missing))
    dispatch = None
    if req.dispatchId is not None:
        dispatch = db.one(conn, "SELECT id, device_id, driver_id, title, created_by FROM dbo.dispatches "
                                "WHERE (:t = 0 OR tenant_id = :t) AND id = :id", t=tenant_id, id=req.dispatchId)
        if not dispatch or dispatch["driver_id"] != driver_id:
            raise ApiException.not_found("Dispatch")
    device_id = req.deviceId
    if device_id is None:
        if dispatch:
            device_id = dispatch["device_id"]
        else:
            cur = drivers.current_of_driver(conn, tenant_id, driver_id, times.now())
            device_id = cur["device_id"] if cur else None
    if device_id is not None:
        _device_ok(conn, tenant_id, device_id)
    answers = {i.key: i for i in req.items}
    items = []
    for k, (label, cat, crit) in template.items():
        a = answers[k]
        items.append({"key": k, "label": label, "category": cat, "critical": crit, "passed": a.passed,
                      "note": blank_to_none(a.note)})
    failed = sum(1 for i in items if not i["passed"])
    critical = any(i["critical"] and not i["passed"] for i in items)
    shift = open_shift(conn, tenant_id, driver_id)
    cid = db.insert_returning_id(conn, "driver_checklists", {
        "tenant_id": tenant_id, "driver_id": driver_id, "device_id": device_id, "dispatch_id": req.dispatchId,
        "shift_id": shift["id"] if shift else None, "items": json.dumps(items), "all_passed": 1 if failed == 0 else 0,
        "failed_count": failed, "note": blank_to_none(req.note), "submitted_at": times.to_db(times.now())})
    if critical and dispatch:
        who = db.scalar(conn, "SELECT name FROM dbo.drivers WHERE id = :id", id=driver_id)
        notifications.notify(conn, tenant_id, dispatch["created_by"], notifications.TYPE_SHIFT, 2,
                             f"Readiness check failed: {dispatch['title']}", f"{who} reported {failed} failed item(s)",
                             "CHECKLIST", cid)
    return checklist_dto(db.one(conn, CHECK_SELECT + " WHERE c.id = :id", id=cid))


@router.get("/checklist-template")
def checklist_template(me: AuthPrincipal = Depends(require("workforce.read"))):
    return envelope.listing([{"key": k, "label": label, "category": cat, "critical": crit}
                             for k, label, cat, crit in CHECKLIST])


@router.get("/checklists")
def list_checklists(driverId: int | None = None, frm: dt.datetime | None = Query(None, alias="from"),
                    to: dt.datetime | None = None, pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
                    me: AuthPrincipal = Depends(require("workforce.read"))):
    rng = ranges.of(frm, to, dt.timedelta(days=7), MAX_SHIFT_RANGE)
    where = (" WHERE (:t = 0 OR c.tenant_id = :t) AND (:d IS NULL OR c.driver_id = :d) AND c.submitted_at >= :f "
             "AND c.submitted_at < :to")
    p = {"t": me.tenant_id, "d": driverId, "f": times.to_db(rng.start), "to": times.to_db(rng.end)}
    with db.read_only() as c:
        total = int(db.scalar(c, "SELECT COUNT(*) FROM dbo.driver_checklists c" + where, **p) or 0)
        rows = db.rows(c, CHECK_SELECT + where + " " + db.page_clause(c.dialect.name, "c.submitted_at DESC, c.id DESC",
                                                                      paging.offset(pageNumber, pageSize), pageSize), **p)
    return envelope.page([checklist_dto(r) for r in rows], total)
