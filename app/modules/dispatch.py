"""Dispatches (trip assignments): scheduling with conflict checks, swap requests, driver responses.

`/api/v1/dispatches`, `/api/v1/swap-requests`. The driver-side actions (accept/decline/start/complete) are plain functions
used by the driver app. GPS auto start/complete lives in `dispatch_gps.py`."""
from __future__ import annotations

import datetime as dt
import json

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import db
from ..common import audit, envelope, paging, ranges, times
from ..common.errors import ApiException, ErrorCode
from ..common.util import blank_to_none
from ..security.deps import require
from ..security.principal import AuthPrincipal
from . import drivers, notifications

router = APIRouter(prefix="/api/v1", tags=["dispatch"])
BLOCKING, WARNING = "BLOCKING", "WARNING"
MAX_DAILY_DUTY = dt.timedelta(hours=10)
MAX_DISPATCH = dt.timedelta(days=3)
ONLINE = (1, 2, 5)
EDITABLE = ("ASSIGNED", "ACCEPTED", "DECLINED")
OPEN = ("ASSIGNED", "ACCEPTED", "IN_PROGRESS")
STATUSES = ("ASSIGNED", "ACCEPTED", "DECLINED", "IN_PROGRESS", "COMPLETED", "CANCELLED")

SELECT = ("SELECT s.id, s.tenant_id, s.device_id, d.name AS device_name, d.terminal_no, s.driver_id, r.name AS driver_name, "
          "r.user_id AS driver_user_id, s.title, s.origin, s.destination, s.route_notes, s.instructions, s.reporting_time, "
          "s.scheduled_start, s.scheduled_end, s.status, s.decline_reason, s.cancel_reason, s.responded_at, s.started_at, "
          "s.completed_at, s.created_by, s.created_at, s.updated_at, "
          "(SELECT MAX(q.id) FROM dbo.dispatch_swap_requests q WHERE q.dispatch_id = s.id AND q.status = 'PENDING') "
          "AS pending_swap_id, s.origin_lat, s.origin_lon, s.origin_radius_m, s.destination_lat, s.destination_lon, "
          "s.destination_radius_m, s.driver_started_at, s.system_started_at, s.driver_completed_at, s.system_completed_at, "
          "s.start_method, s.completion_method, s.gps_status, s.gps_checked_at FROM dbo.dispatches s "
          "JOIN dbo.devices d ON d.id = s.device_id JOIN dbo.drivers r ON r.id = s.driver_id")
SWAP_SELECT = ("SELECT q.id, q.dispatch_id, s.title, s.scheduled_start, s.scheduled_end, q.from_driver_id, "
               "fr.name AS from_name, q.to_driver_id, tr.name AS to_name, q.reason, q.status, q.requested_by, "
               "u.display_name AS requested_by_name, q.decided_by, q.decided_at, q.decision_note, q.created_at "
               "FROM dbo.dispatch_swap_requests q JOIN dbo.dispatches s ON s.id = q.dispatch_id "
               "JOIN dbo.drivers fr ON fr.id = q.from_driver_id LEFT JOIN dbo.drivers tr ON tr.id = q.to_driver_id "
               "LEFT JOIN dbo.users u ON u.id = q.requested_by")


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


def _u(v):
    return None if v is None else times.as_utc(v)


def _in(prefix: str, values) -> tuple[str, dict]:
    values = list(values)
    return ", ".join(f":{prefix}{i}" for i in range(len(values))), {f"{prefix}{i}": v for i, v in enumerate(values)}


def has_gps_points(r: dict) -> bool:
    return all(r[k] is not None for k in ("origin_lat", "origin_lon", "destination_lat", "destination_lon"))


def journey_start(r: dict):
    return _u(r["system_started_at"] or r["driver_started_at"] or r["started_at"])


def journey_end(r: dict):
    return _u(r["system_completed_at"] or r["driver_completed_at"] or r["completed_at"])


def dto(r: dict) -> dict:
    return {"id": r["id"], "deviceId": r["device_id"], "deviceName": r["device_name"], "terminalNo": r["terminal_no"],
            "driverId": r["driver_id"], "driverName": r["driver_name"], "driverUserId": r["driver_user_id"],
            "title": r["title"], "origin": r["origin"], "destination": r["destination"], "routeNotes": r["route_notes"],
            "instructions": r["instructions"], "reportingTime": _f(r["reporting_time"]),
            "scheduledStart": _f(r["scheduled_start"]), "scheduledEnd": _f(r["scheduled_end"]), "status": r["status"],
            "declineReason": r["decline_reason"], "cancelReason": r["cancel_reason"], "respondedAt": _f(r["responded_at"]),
            "startedAt": _f(r["started_at"]), "completedAt": _f(r["completed_at"]), "createdBy": r["created_by"],
            "createdAt": _f(r["created_at"]), "updatedAt": _f(r["updated_at"]),
            "pendingSwapRequestId": r["pending_swap_id"], "originLat": r["origin_lat"], "originLon": r["origin_lon"],
            "originRadiusM": r["origin_radius_m"], "destinationLat": r["destination_lat"],
            "destinationLon": r["destination_lon"], "destinationRadiusM": r["destination_radius_m"],
            "driverStartedAt": _f(r["driver_started_at"]), "systemStartedAt": _f(r["system_started_at"]),
            "driverCompletedAt": _f(r["driver_completed_at"]), "systemCompletedAt": _f(r["system_completed_at"]),
            "startMethod": r["start_method"], "completionMethod": r["completion_method"], "gpsStatus": r["gps_status"],
            "gpsCheckedAt": _f(r["gps_checked_at"])}


def swap_dto(r: dict) -> dict:
    return {"id": r["id"], "dispatchId": r["dispatch_id"], "dispatchTitle": r["title"],
            "scheduledStart": _f(r["scheduled_start"]), "scheduledEnd": _f(r["scheduled_end"]),
            "fromDriverId": r["from_driver_id"], "fromDriverName": r["from_name"], "toDriverId": r["to_driver_id"],
            "toDriverName": r["to_name"], "reason": r["reason"], "status": r["status"], "requestedBy": r["requested_by"],
            "requestedByName": r["requested_by_name"], "decidedBy": r["decided_by"], "decidedAt": _f(r["decided_at"]),
            "decisionNote": r["decision_note"], "createdAt": _f(r["created_at"])}


def find(conn, tenant_id, did) -> dict | None:
    return db.one(conn, SELECT + " WHERE (:t = 0 OR s.tenant_id = :t) AND s.id = :id", t=tenant_id, id=did)


def load(conn, tenant_id, did) -> dict:
    r = find(conn, tenant_id, did)
    if not r:
        raise ApiException.not_found("Dispatch")
    return r


def own(conn, tenant_id, driver_id, did) -> dict:
    r = find(conn, tenant_id, did)
    if not r or r["driver_id"] != driver_id:
        raise ApiException.not_found("Dispatch")
    return r


# ---- request ----------------------------------------------------------------------------------------------------
class DispatchRequest(BaseModel):
    deviceId: int
    driverId: int
    title: str = Field(min_length=1, max_length=150, pattern=r"\S")
    origin: str | None = Field(None, max_length=300)
    destination: str | None = Field(None, max_length=300)
    routeNotes: str | None = Field(None, max_length=1000)
    instructions: str | None = Field(None, max_length=1000)
    reportingTime: dt.datetime | None = None
    scheduledStart: dt.datetime
    scheduledEnd: dt.datetime
    originLat: float | None = Field(None, ge=-90, le=90)
    originLon: float | None = Field(None, ge=-180, le=180)
    originRadiusM: int | None = Field(None, ge=20, le=5000)
    destinationLat: float | None = Field(None, ge=-90, le=90)
    destinationLon: float | None = Field(None, ge=-180, le=180)
    destinationRadiusM: int | None = Field(None, ge=20, le=5000)


class ReasonRequest(BaseModel):
    reason: str | None = Field(None, max_length=500)


class SwapRequest(BaseModel):
    toDriverId: int | None = None
    reason: str | None = Field(None, max_length=500)


class DecisionRequest(BaseModel):
    toDriverId: int | None = None
    note: str | None = Field(None, max_length=500)


def _validate(req: DispatchRequest) -> None:
    start, end = _u(req.scheduledStart), _u(req.scheduledEnd)
    if not end > start:
        raise ApiException(ErrorCode.INVALID_VALUE, "scheduledEnd must be after scheduledStart")
    if end - start > MAX_DISPATCH:
        raise ApiException(ErrorCode.INVALID_VALUE, "A dispatch may last at most 3 days")
    if req.reportingTime is not None and _u(req.reportingTime) > start:
        raise ApiException(ErrorCode.INVALID_VALUE, "reportingTime must not be after scheduledStart")
    if (req.originLat is None) != (req.originLon is None):
        raise ApiException(ErrorCode.INVALID_VALUE, "originLat and originLon must be given together")
    if (req.destinationLat is None) != (req.destinationLon is None):
        raise ApiException(ErrorCode.INVALID_VALUE, "destinationLat and destinationLon must be given together")


def _values(req: DispatchRequest) -> dict:
    gps = None not in (req.originLat, req.originLon, req.destinationLat, req.destinationLon)
    return {"device_id": req.deviceId, "driver_id": req.driverId, "title": req.title.strip(),
            "origin": blank_to_none(req.origin), "destination": blank_to_none(req.destination),
            "route_notes": blank_to_none(req.routeNotes), "instructions": blank_to_none(req.instructions),
            "reporting_time": None if req.reportingTime is None else times.to_db(_u(req.reportingTime)),
            "scheduled_start": times.to_db(_u(req.scheduledStart)), "scheduled_end": times.to_db(_u(req.scheduledEnd)),
            "origin_lat": req.originLat, "origin_lon": req.originLon, "origin_radius_m": req.originRadiusM,
            "destination_lat": req.destinationLat, "destination_lon": req.destinationLon,
            "destination_radius_m": req.destinationRadiusM, "gps_status": "PENDING" if gps else "NO_LOCATION"}


# ---- conflict checks --------------------------------------------------------------------------------------------
def check(code, passed, severity, message, related=None) -> dict:
    return {"code": code, "passed": passed, "severity": severity, "message": message, "relatedId": related}


def overlapping(conn, tenant_id, driver_id, device_id, start, end, exclude_id) -> list[dict]:
    return db.rows(conn, SELECT + " WHERE (:t = 0 OR s.tenant_id = :t) AND s.status IN ('ASSIGNED','ACCEPTED','IN_PROGRESS') "
                                  "AND s.scheduled_start < :e AND s.scheduled_end > :s AND (:x IS NULL OR s.id <> :x) "
                                  "AND ((:dr IS NOT NULL AND s.driver_id = :dr) OR (:dv IS NOT NULL AND s.device_id = :dv)) "
                                  "ORDER BY s.scheduled_start", t=tenant_id, dr=driver_id, dv=device_id, x=exclude_id,
                   s=times.to_db(start), e=times.to_db(end))


def _describe(rows: list[dict]) -> str:
    return ", ".join(f"#{r['id']} {r['title']} ({_f(r['scheduled_start'])} - {_f(r['scheduled_end'])})" for r in rows)


def vehicle_ref(conn, tenant_id, device_id) -> dict | None:
    return db.one(conn, "SELECT d.id, d.name, d.expires_at, d.insurance_due_at, d.maintenance_due_at, ls.status_code, "
                        "ls.received_at FROM dbo.devices d LEFT JOIN dbo.device_latest_state ls ON ls.device_id = d.id "
                        "WHERE (:t = 0 OR d.tenant_id = :t) AND d.id = :id AND d.deleted_at IS NULL",
                  t=tenant_id, id=device_id)


def evaluate(conn, tenant_id: int, driver_id: int, device_id: int, start: dt.datetime, end: dt.datetime,
             exclude_id: int | None) -> list[dict]:
    driver = db.one(conn, drivers.COLUMNS + " WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND deleted_at IS NULL",
                    t=tenant_id, id=driver_id)
    if not driver:
        raise ApiException(ErrorCode.INVALID_REFERENCE, "Unknown driver")
    vehicle = vehicle_ref(conn, tenant_id, device_id)
    if not vehicle:
        raise ApiException(ErrorCode.INVALID_REFERENCE, "Unknown vehicle (device)")
    start_day = start.date()
    end_day = (end - dt.timedelta(milliseconds=1)).date()
    checks: list[dict] = []
    active = driver["status"] == "ACTIVE"
    checks.append(check("DRIVER_ACTIVE", active, BLOCKING, "Driver is active" if active else "Driver is inactive", driver_id))
    lic = drivers.licence(driver)
    has_lic = lic["number"] is not None
    checks.append(check("LICENCE_PRESENT", has_lic, WARNING,
                        "Licence number on file" if has_lic else "No licence number on file", driver_id))
    exp = lic["expiresOn"]
    if exp is not None:
        valid = not exp < end_day
        checks.append(check("LICENCE_VALID", valid, BLOCKING,
                            f"Licence valid until {exp}" if valid else f"Licence expires {exp}, before the trip ends",
                            driver_id))
        comfortable = not exp < end_day + dt.timedelta(days=drivers.LICENCE_WARNING_DAYS)
        if valid:
            checks.append(check("LICENCE_EXPIRING", comfortable, WARNING,
                                "Licence not expiring soon" if comfortable
                                else f"Licence expires within {drivers.LICENCE_WARNING_DAYS} days ({exp})", driver_id))
    leave = db.rows(conn, "SELECT id, status, start_date, end_date, leave_type FROM dbo.driver_leave_requests "
                          "WHERE (:t = 0 OR tenant_id = :t) AND driver_id = :d AND status IN ('PENDING','APPROVED') "
                          "AND start_date <= :e AND end_date >= :s ORDER BY start_date",
                    t=tenant_id, d=driver_id, s=start_day, e=end_day)
    approved = next((l for l in leave if l["status"] == "APPROVED"), None)
    checks.append(check("DRIVER_ON_LEAVE", approved is None, BLOCKING,
                        "No approved leave" if approved is None else
                        f"Driver is on approved {approved['leave_type']} leave {drivers.to_date(approved['start_date'])} "
                        f"to {drivers.to_date(approved['end_date'])}", approved and approved["id"]))
    pending = next((l for l in leave if l["status"] == "PENDING"), None)
    checks.append(check("LEAVE_PENDING", pending is None, WARNING,
                        "No pending leave request" if pending is None else
                        f"Driver has a pending leave request {drivers.to_date(pending['start_date'])} to "
                        f"{drivers.to_date(pending['end_date'])}", pending and pending["id"]))
    d_over = overlapping(conn, tenant_id, driver_id, None, start, end, exclude_id)
    checks.append(check("DRIVER_DOUBLE_BOOKED", not d_over, BLOCKING,
                        "Driver has no overlapping trip" if not d_over else f"Driver already has {_describe(d_over)}",
                        d_over[0]["id"] if d_over else None))
    v_over = overlapping(conn, tenant_id, None, device_id, start, end, exclude_id)
    checks.append(check("VEHICLE_DOUBLE_BOOKED", not v_over, BLOCKING,
                        "Vehicle has no overlapping trip" if not v_over else f"Vehicle already has {_describe(v_over)}",
                        v_over[0]["id"] if v_over else None))
    day_lo, day_hi = times.utc_day_start(start_day), times.utc_day_start(start_day) + dt.timedelta(days=1)
    same_day = db.rows(conn, "SELECT scheduled_start, scheduled_end FROM dbo.dispatches WHERE (:t = 0 OR tenant_id = :t) "
                             "AND driver_id = :d AND status IN ('ASSIGNED','ACCEPTED','IN_PROGRESS') "
                             "AND scheduled_start >= :lo AND scheduled_start < :hi AND (:x IS NULL OR id <> :x)",
                       t=tenant_id, d=driver_id, lo=times.to_db(day_lo), hi=times.to_db(day_hi), x=exclude_id)
    scheduled = sum((_u(r["scheduled_end"]) - _u(r["scheduled_start"])).total_seconds() for r in same_day) \
        + (end - start).total_seconds()
    within = scheduled <= MAX_DAILY_DUTY.total_seconds()
    checks.append(check("LONG_DUTY", within, WARNING, f"{scheduled / 3600.0:.1f} h scheduled on {start_day} "
                                                       f"(limit {int(MAX_DAILY_DUTY.total_seconds() // 3600)} h)", driver_id))
    cur = drivers.current_of_device(conn, tenant_id, device_id, start)
    assigned = cur["driver_id"] if cur else None
    same = assigned is None or assigned == driver_id
    checks.append(check("VEHICLE_ASSIGNED_TO_OTHER_DRIVER", same, WARNING,
                        "Vehicle not assigned to another driver" if same
                        else "Vehicle is assigned to another driver at the trip start", assigned))
    exp_at = _u(vehicle["expires_at"])
    ok = exp_at is None or exp_at > end
    checks.append(check("VEHICLE_SERVICE_ACTIVE", ok, BLOCKING, "Device service active" if ok
                        else f"Device service expires {_f(exp_at)}, before the trip ends", device_id))
    ins = _u(vehicle["insurance_due_at"])
    ok = ins is None or ins > end
    checks.append(check("VEHICLE_INSURANCE", ok, WARNING, "Insurance not due" if ok else f"Insurance due {_f(ins)}", device_id))
    mnt = _u(vehicle["maintenance_due_at"])
    ok = mnt is None or mnt > end
    checks.append(check("VEHICLE_MAINTENANCE", ok, WARNING, "Maintenance not due" if ok
                        else f"Maintenance due {_f(mnt)}", device_id))
    return checks


def _check_result(checks: list[dict]) -> dict:
    failed = [c for c in checks if not c["passed"]]
    return {"ok": not any(c["severity"] == BLOCKING for c in failed), "conflicts": failed}


def _require_no_blocking(result: dict) -> None:
    if not result["ok"]:
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "Dispatch conflicts: " + "; ".join(
            f"{c['code']} - {c['message']}" for c in result["conflicts"] if c["severity"] == BLOCKING))


def check_request(conn, tenant_id: int, req: DispatchRequest, exclude_id) -> dict:
    _validate(req)
    return _check_result(evaluate(conn, tenant_id, req.driverId, req.deviceId, _u(req.scheduledStart),
                                  _u(req.scheduledEnd), exclude_id))


# ---- state helpers ----------------------------------------------------------------------------------------------
def _notify_driver(conn, d: dict, title: str, body: str | None) -> None:
    notifications.notify(conn, d["tenant_id"], d["driver_user_id"], notifications.TYPE_DISPATCH, 3, title, body,
                         "DISPATCH", d["id"])


def _notify_creator(conn, d: dict, title: str, body: str | None) -> None:
    notifications.notify(conn, d["tenant_id"], d["created_by"], notifications.TYPE_DISPATCH, 3, title, body,
                         "DISPATCH", d["id"])


def transition(conn, d: dict, from_: tuple, to: str, column: str | None = None, reason_col: str | None = None,
               reason: str | None = None) -> None:
    marks, params = _in("f", from_)
    now = times.to_db(times.now())
    sets = "status = :to, updated_at = :now" + (f", {column} = :now" if column else "") \
        + (f", {reason_col} = :reason" if reason_col else "")
    n = db.execute(conn, f"UPDATE dbo.dispatches SET {sets} WHERE (:t = 0 OR tenant_id = :t) AND id = :id "
                         f"AND status IN ({marks})", t=d["tenant_id"], id=d["id"], to=to, now=now,
                   reason=(blank_to_none(reason) or None) and blank_to_none(reason)[:500], **params)
    if not n:
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, f"The dispatch is {d['status']}; this action needs status "
                                                            + " or ".join(sorted(from_)))


def unlink_trips(conn, tenant_id, did) -> None:
    db.execute(conn, "UPDATE dbo.trips SET dispatch_id = NULL WHERE tenant_id = :t AND dispatch_id = :id", t=tenant_id, id=did)


def cancel_pending_swaps(conn, tenant_id, did) -> None:
    db.execute(conn, "UPDATE dbo.dispatch_swap_requests SET status = 'CANCELLED', decided_at = :now "
                     "WHERE (:t = 0 OR tenant_id = :t) AND dispatch_id = :id AND status = 'PENDING'",
               t=tenant_id, id=did, now=times.to_db(times.now()))


def _active_driver(conn, tenant_id, driver_id) -> None:
    r = db.one(conn, "SELECT status FROM dbo.drivers WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND deleted_at IS NULL",
               t=tenant_id, id=driver_id)
    if not r or r["status"] != "ACTIVE":
        raise ApiException(ErrorCode.INVALID_REFERENCE, "Unknown or inactive driver")


# ---- core operations --------------------------------------------------------------------------------------------
def create_dispatch(conn, actor: AuthPrincipal, tenant_id: int, req: DispatchRequest) -> dict:
    _require_no_blocking(check_request(conn, tenant_id, req, None))
    values = _values(req)
    did = db.insert_returning_id(conn, "dispatches", {**values, "tenant_id": tenant_id, "status": "ASSIGNED",
                                                      "created_by": actor.user_id,
                                                      "created_at": times.to_db(times.now()),
                                                      "updated_at": times.to_db(times.now())})
    row = load(conn, tenant_id, did)
    _notify_driver(conn, row, f"New trip assigned: {row['title']}",
                   f"Starts {_f(row['scheduled_start'])} with {row['device_name']}")
    audit.record(conn, tenant_id, actor.user_id, "DISPATCH_CREATE", "DISPATCH", did, None,
                 {"driverId": req.driverId, "deviceId": req.deviceId, "start": _f(row["scheduled_start"])})
    return row


def update_dispatch(conn, actor: AuthPrincipal, tenant_id: int, did: int, req: DispatchRequest) -> dict:
    before = load(conn, tenant_id, did)
    if before["status"] not in EDITABLE:
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, f"A dispatch that is {before['status']} cannot be edited")
    _require_no_blocking(check_request(conn, tenant_id, req, did))
    v = _values(req)
    sets = ", ".join(f"{k} = :{k}" for k in v)
    db.execute(conn, f"UPDATE dbo.dispatches SET {sets}, status = 'ASSIGNED', decline_reason = NULL, responded_at = NULL, "
                     "updated_at = :now_, gps_checked_at = NULL WHERE (:t = 0 OR tenant_id = :t) AND id = :id",
               t=tenant_id, id=did, now_=times.to_db(times.now()), **v)
    unlink_trips(conn, tenant_id, did)
    if before["driver_id"] != req.driverId:
        cancel_pending_swaps(conn, tenant_id, did)
        _notify_driver(conn, before, f"Trip unassigned: {before['title']}", "You are no longer assigned to this trip")
    row = load(conn, tenant_id, did)
    _notify_driver(conn, row, f"Trip updated: {row['title']}", f"Starts {_f(row['scheduled_start'])} with {row['device_name']}")
    audit.record(conn, tenant_id, actor.user_id, "DISPATCH_UPDATE", "DISPATCH", did,
                 {"driverId": before["driver_id"], "start": _f(before["scheduled_start"])},
                 {"driverId": req.driverId, "start": _f(row["scheduled_start"])})
    return row


def cancel_dispatch(conn, actor: AuthPrincipal, tenant_id: int, did: int, reason: str | None) -> dict:
    before = load(conn, tenant_id, did)
    transition(conn, before, EDITABLE, "CANCELLED", None, "cancel_reason", reason)
    cancel_pending_swaps(conn, tenant_id, did)
    _notify_driver(conn, before, f"Trip cancelled: {before['title']}", reason)
    audit.record(conn, tenant_id, actor.user_id, "DISPATCH_CANCEL", "DISPATCH", did, {"status": before["status"]},
                 {"status": "CANCELLED"})
    return load(conn, tenant_id, did)


def _critical_failed(items) -> bool:
    try:
        return any(i.get("critical") and not i.get("passed", True) for i in json.loads(items or "[]"))
    except ValueError:
        return True


def verification(conn, tenant_id: int, did: int) -> dict:
    d = load(conn, tenant_id, did)
    start, end = _u(d["scheduled_start"]), _u(d["scheduled_end"])
    checks = evaluate(conn, tenant_id, d["driver_id"], d["device_id"], start, end, d["id"])
    accepted = d["status"] in ("ACCEPTED", "IN_PROGRESS", "COMPLETED")
    checks.append(check("DRIVER_ACCEPTED", accepted, WARNING, "The driver accepted the trip" if accepted
                        else f"The driver has not accepted the trip ({d['status']})"))
    cl = db.rows(conn, "SELECT id, all_passed, failed_count, submitted_at, items FROM dbo.driver_checklists "
                       "WHERE (:t = 0 OR tenant_id = :t) AND (dispatch_id = :di OR (driver_id = :dr AND device_id = :dv "
                       "AND submitted_at >= :since)) ORDER BY submitted_at DESC, id DESC",
                 t=tenant_id, di=did, dr=d["driver_id"], dv=d["device_id"],
                 since=times.to_db(start - dt.timedelta(hours=12)))
    if not cl:
        checks.append(check("READINESS_CHECKLIST", False, WARNING, "No readiness checklist submitted for this trip"))
    else:
        c = cl[0]
        crit = _critical_failed(c["items"])
        passed = bool(c["all_passed"])
        checks.append(check("READINESS_CHECKLIST", passed, BLOCKING if crit else WARNING,
                            f"Readiness checklist passed at {_f(c['submitted_at'])}" if passed else
                            f"{c['failed_count']} readiness checklist item(s) failed"
                            + (", including critical items" if crit else ""), c["id"]))
    v = vehicle_ref(conn, tenant_id, d["device_id"])
    online = v is not None and v["status_code"] is not None and int(v["status_code"]) in ONLINE
    checks.append(check("VEHICLE_ONLINE", online, WARNING, "The vehicle device is online" if online else
                        "The vehicle device is offline or has never reported"
                        + (f" (last data {_f(v['received_at'])})" if v and v["received_at"] else ""), d["device_id"]))
    ready = d["status"] not in ("CANCELLED", "DECLINED") and not any(
        not c["passed"] and c["severity"] == BLOCKING for c in checks)
    return {"dispatchId": d["id"], "status": d["status"], "ready": ready, "checks": checks}


def search(conn, tenant_id, frm, to, statuses, driver_id, device_id, page_number, page_size):
    start = frm if frm is not None else times.utc_day_start(times.today_utc())
    end = to if to is not None else _u(start) + dt.timedelta(days=7)
    rng = ranges.of(start, end, dt.timedelta(days=7), dt.timedelta(days=92))
    where = " WHERE (:t = 0 OR s.tenant_id = :t) AND s.scheduled_start < :to AND s.scheduled_end > :f"
    p = {"t": tenant_id, "f": times.to_db(rng.start), "to": times.to_db(rng.end), "dr": driver_id, "dv": device_id}
    if statuses:
        marks, sp = _in("st", statuses)
        where += f" AND s.status IN ({marks})"
        p.update(sp)
    where += " AND (:dr IS NULL OR s.driver_id = :dr) AND (:dv IS NULL OR s.device_id = :dv)"
    total = int(db.scalar(conn, "SELECT COUNT(*) FROM dbo.dispatches s" + where, **p) or 0)
    rows = db.rows(conn, SELECT + where + " " + db.page_clause(conn.dialect.name, "s.scheduled_start, s.id",
                                                                paging.offset(page_number, page_size), page_size), **p)
    return rows, total


# ---- driver-side actions (used by the driver app) ----------------------------------------------------------------
def _gps_started(d: dict) -> bool:
    return d["start_method"] == "GPS_AUTO" and d["status"] in ("IN_PROGRESS", "COMPLETED")


def _stamp(conn, sql: str, tenant_id, did, at) -> bool:
    return db.execute(conn, sql, t=tenant_id, id=did, at=times.to_db(at), now=times.to_db(times.now())) > 0


def record_driver_start(conn, tenant_id, did, at) -> bool:
    return _stamp(conn, "UPDATE dbo.dispatches SET driver_started_at = :at, start_method = COALESCE(start_method, 'MANUAL'), "
                        "updated_at = :now WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND driver_started_at IS NULL",
                  tenant_id, did, at)


def record_driver_completion(conn, tenant_id, did, at) -> bool:
    return _stamp(conn, "UPDATE dbo.dispatches SET driver_completed_at = :at, "
                        "completion_method = COALESCE(completion_method, 'MANUAL'), updated_at = :now "
                        "WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND driver_completed_at IS NULL",
                  tenant_id, did, at)


def accept(conn, actor, tenant_id, driver_id, did) -> dict:
    d = own(conn, tenant_id, driver_id, did)
    if _gps_started(d) and d["responded_at"] is None:
        _stamp(conn, "UPDATE dbo.dispatches SET responded_at = :at, updated_at = :now WHERE (:t = 0 OR tenant_id = :t) "
                     "AND id = :id AND status = 'IN_PROGRESS' AND start_method = 'GPS_AUTO' AND responded_at IS NULL",
               tenant_id, did, times.now())
        return load(conn, tenant_id, did)
    transition(conn, d, ("ASSIGNED",), "ACCEPTED", "responded_at")
    _notify_creator(conn, d, f"Trip accepted: {d['title']}", f"{d['driver_name']} accepted the trip")
    return load(conn, tenant_id, did)


def decline(conn, actor, tenant_id, driver_id, did, reason) -> dict:
    d = own(conn, tenant_id, driver_id, did)
    transition(conn, d, ("ASSIGNED", "ACCEPTED"), "DECLINED", "responded_at", "decline_reason", reason)
    _notify_creator(conn, d, f"Trip declined: {d['title']}",
                    f"{d['driver_name']} declined" + (f": {reason}" if reason else ""))
    return load(conn, tenant_id, did)


def start(conn, actor, tenant_id, driver_id, did) -> dict:
    d = own(conn, tenant_id, driver_id, did)
    now = times.now()
    if _gps_started(d):
        if record_driver_start(conn, tenant_id, did, now):
            audit.record(conn, tenant_id, actor.user_id, "DISPATCH_DRIVER_START", "DISPATCH", did, None,
                         {"driverStartedAt": _f(now), "startMethod": "GPS_AUTO"})
        return load(conn, tenant_id, did)
    transition(conn, d, ("ACCEPTED",), "IN_PROGRESS", "started_at")
    record_driver_start(conn, tenant_id, did, now)
    _notify_creator(conn, d, f"Trip started: {d['title']}", f"{d['driver_name']} started the trip")
    return load(conn, tenant_id, did)


def complete(conn, actor, tenant_id, driver_id, did) -> dict:
    d = own(conn, tenant_id, driver_id, did)
    now = times.now()
    if d["status"] == "COMPLETED" and d["completion_method"] == "GPS_AUTO":
        if record_driver_completion(conn, tenant_id, did, now):
            audit.record(conn, tenant_id, actor.user_id, "DISPATCH_DRIVER_COMPLETE", "DISPATCH", did, None,
                         {"driverCompletedAt": _f(now), "completionMethod": "GPS_AUTO"})
        return load(conn, tenant_id, did)
    transition(conn, d, ("IN_PROGRESS",), "COMPLETED", "completed_at")
    record_driver_completion(conn, tenant_id, did, now)
    _notify_creator(conn, d, f"Trip completed: {d['title']}", f"{d['driver_name']} completed the trip")
    return load(conn, tenant_id, did)


STAGES = {
    "CURRENT": (" AND s.status = 'IN_PROGRESS'", " ORDER BY COALESCE(s.started_at, s.scheduled_start) DESC, s.id DESC"),
    "UPCOMING": (" AND s.status IN ('ASSIGNED','ACCEPTED') AND s.scheduled_end > :now AND s.scheduled_start < :to",
                 " ORDER BY s.scheduled_start, s.id"),
    "COMPLETED": (" AND s.status = 'COMPLETED' AND s.completed_at >= :f AND s.completed_at < :to",
                  " ORDER BY s.completed_at DESC, s.id DESC"),
}


def search_stage(conn, tenant_id, stage, now, frm, to, driver_id, device_id, page_number, page_size):
    stage_where, order = STAGES[stage]
    where = (" WHERE (:t = 0 OR s.tenant_id = :t) AND (:dr IS NULL OR s.driver_id = :dr) "
             "AND (:dv IS NULL OR s.device_id = :dv)" + stage_where)
    p = {"t": tenant_id, "dr": driver_id, "dv": device_id, "now": times.to_db(now), "f": times.to_db(frm),
         "to": times.to_db(to)}
    total = int(db.scalar(conn, "SELECT COUNT(*) FROM dbo.dispatches s" + where, **p) or 0)
    # page_clause appends its own ORDER BY; stage orderings are inlined here instead
    off = paging.offset(page_number, page_size)
    if conn.dialect.name == "mssql":
        sql = SELECT + where + order + f" OFFSET {off} ROWS FETCH NEXT {int(page_size)} ROWS ONLY"
    else:
        sql = SELECT + where + order + f" LIMIT {int(page_size)} OFFSET {off}"
    return db.rows(conn, sql, **p), total


# ---- swaps ------------------------------------------------------------------------------------------------------
def find_swap(conn, tenant_id, sid) -> dict | None:
    return db.one(conn, SWAP_SELECT + " WHERE (:t = 0 OR q.tenant_id = :t) AND q.id = :id", t=tenant_id, id=sid)


def _pending_swap(conn, tenant_id, sid) -> dict:
    s = find_swap(conn, tenant_id, sid)
    if not s:
        raise ApiException.not_found("Swap request")
    if s["status"] != "PENDING":
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, f"The swap request is {s['status']}")
    return s


def request_swap(conn, actor, tenant_id, did, req: SwapRequest) -> dict:
    d = load(conn, tenant_id, did)
    if d["status"] not in EDITABLE:
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, f"A dispatch that is {d['status']} cannot be reassigned")
    if d["pending_swap_id"] is not None:
        raise ApiException(ErrorCode.DUPLICATE, "A swap request is already pending for this dispatch")
    if req.toDriverId is not None:
        if req.toDriverId == d["driver_id"]:
            raise ApiException(ErrorCode.INVALID_VALUE, "toDriverId is already the assigned driver")
        _active_driver(conn, tenant_id, req.toDriverId)
    sid = db.insert_returning_id(conn, "dispatch_swap_requests", {
        "tenant_id": tenant_id, "dispatch_id": did, "from_driver_id": d["driver_id"], "to_driver_id": req.toDriverId,
        "reason": (blank_to_none(req.reason) or None) and blank_to_none(req.reason)[:500], "status": "PENDING",
        "requested_by": actor.user_id, "created_at": times.to_db(times.now())})
    audit.record(conn, tenant_id, actor.user_id, "SWAP_REQUEST", "DISPATCH", did, None,
                 {"swapRequestId": sid, "toDriverId": str(req.toDriverId)})
    return find_swap(conn, tenant_id, sid)


def _decide_swap(conn, tenant_id, sid, status, to_driver, decided_by, note) -> bool:
    return db.execute(conn, "UPDATE dbo.dispatch_swap_requests SET status = :st, to_driver_id = COALESCE(:td, to_driver_id), "
                            "decided_by = :by, decided_at = :now, decision_note = :note WHERE (:t = 0 OR tenant_id = :t) "
                            "AND id = :id AND status = 'PENDING'", t=tenant_id, id=sid, st=status, td=to_driver,
                      by=decided_by, now=times.to_db(times.now()), note=(blank_to_none(note) or None) and blank_to_none(note)[:500]) > 0


def approve_swap(conn, actor, tenant_id, sid, req: DecisionRequest) -> dict:
    swap = _pending_swap(conn, tenant_id, sid)
    target = req.toDriverId if req.toDriverId is not None else swap["to_driver_id"]
    if target is None:
        raise ApiException(ErrorCode.INVALID_VALUE, "toDriverId is required: the request does not name a replacement")
    if target == swap["from_driver_id"]:
        raise ApiException(ErrorCode.INVALID_VALUE, "The replacement must be a different driver")
    d = load(conn, tenant_id, swap["dispatch_id"])
    if d["status"] not in EDITABLE:
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, f"A dispatch that is {d['status']} cannot be reassigned")
    _require_no_blocking(_check_result(evaluate(conn, tenant_id, target, d["device_id"], _u(d["scheduled_start"]),
                                                _u(d["scheduled_end"]), d["id"])))
    if not _decide_swap(conn, tenant_id, sid, "APPROVED", target, actor.user_id, req.note):
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "The swap request is no longer pending")
    db.execute(conn, "UPDATE dbo.dispatches SET driver_id = :dr, status = 'ASSIGNED', decline_reason = NULL, "
                     "responded_at = NULL, updated_at = :now WHERE (:t = 0 OR tenant_id = :t) AND id = :id",
               t=tenant_id, id=d["id"], dr=target, now=times.to_db(times.now()))
    _notify_driver(conn, d, f"Trip reassigned: {d['title']}", "Your swap request was approved; you are no longer assigned")
    updated = load(conn, tenant_id, d["id"])
    _notify_driver(conn, updated, f"New trip assigned: {updated['title']}",
                   f"Starts {_f(updated['scheduled_start'])} with {updated['device_name']}")
    if swap["requested_by"] is not None and swap["requested_by"] != d["driver_user_id"]:
        notifications.notify(conn, tenant_id, swap["requested_by"], notifications.TYPE_SWAP, 3,
                             f"Swap approved: {d['title']}", f"Reassigned to {updated['driver_name']}", "DISPATCH", d["id"])
    audit.record(conn, tenant_id, actor.user_id, "SWAP_APPROVE", "DISPATCH", d["id"], {"driverId": d["driver_id"]},
                 {"driverId": target, "swapRequestId": sid})
    return find_swap(conn, tenant_id, sid)


def reject_swap(conn, actor, tenant_id, sid, note) -> dict:
    swap = _pending_swap(conn, tenant_id, sid)
    if not _decide_swap(conn, tenant_id, sid, "REJECTED", None, actor.user_id, note):
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "The swap request is no longer pending")
    notifications.notify(conn, tenant_id, swap["requested_by"], notifications.TYPE_SWAP, 3,
                         f"Swap rejected: {swap['title']}", note, "DISPATCH", swap["dispatch_id"])
    audit.record(conn, tenant_id, actor.user_id, "SWAP_REJECT", "DISPATCH", swap["dispatch_id"], None,
                 {"swapRequestId": sid})
    return find_swap(conn, tenant_id, sid)


# ---- endpoints --------------------------------------------------------------------------------------------------
@router.get("/dispatches")
def list_dispatches(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
                    status: list[str] | None = Query(None), driverId: int | None = None, deviceId: int | None = None,
                    pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
                    me: AuthPrincipal = Depends(require("dispatch.read"))):
    with db.read_only() as c:
        rows, total = search(c, me.tenant_id, frm, to, status, driverId, deviceId, pageNumber, pageSize)
    return envelope.page([dto(r) for r in rows], total)


@router.get("/dispatches/conflicts")
def conflicts(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
              me: AuthPrincipal = Depends(require("dispatch.read"))):
    out = []
    with db.read_only() as c:
        rows, _ = search(c, me.tenant_id, frm, to, list(OPEN), None, None, 1, 500)
        for d in rows:
            failed = [x for x in evaluate(c, me.tenant_id, d["driver_id"], d["device_id"], _u(d["scheduled_start"]),
                                          _u(d["scheduled_end"]), d["id"]) if not x["passed"]]
            if failed:
                out.append({"dispatchId": d["id"], "title": d["title"], "driverId": d["driver_id"],
                            "driverName": d["driver_name"], "deviceId": d["device_id"], "deviceName": d["device_name"],
                            "scheduledStart": _f(d["scheduled_start"]), "scheduledEnd": _f(d["scheduled_end"]),
                            "conflicts": failed})
    return envelope.listing(out)


@router.post("/dispatches/check")
def check_endpoint(body: DispatchRequest, me: AuthPrincipal = Depends(require("dispatch.read"))):
    with db.read_only() as c:
        return envelope.ok(check_request(c, me.tenant_id, body, None))


@router.get("/dispatches/{did}")
def get_dispatch(did: int, me: AuthPrincipal = Depends(require("dispatch.read"))):
    with db.read_only() as c:
        return envelope.ok(dto(load(c, me.tenant_id, did)))


@router.get("/dispatches/{did}/verification")
def verify(did: int, me: AuthPrincipal = Depends(require("dispatch.read"))):
    with db.read_only() as c:
        return envelope.ok(verification(c, me.tenant_id, did))


@router.post("/dispatches")
def create(body: DispatchRequest, me: AuthPrincipal = Depends(require("dispatch.create"))):
    t = me.require_tenant()
    with db.transaction() as c:
        return envelope.created(dto(create_dispatch(c, me, t, body)))


@router.put("/dispatches/{did}")
def update(did: int, body: DispatchRequest, me: AuthPrincipal = Depends(require("dispatch.update"))):
    t = me.require_tenant()
    with db.transaction() as c:
        return envelope.ok(dto(update_dispatch(c, me, t, did, body)))


@router.post("/dispatches/{did}/cancel")
def cancel(did: int, body: ReasonRequest | None = None, me: AuthPrincipal = Depends(require("dispatch.update"))):
    t = me.require_tenant()
    with db.transaction() as c:
        return envelope.ok(dto(cancel_dispatch(c, me, t, did, body.reason if body else None)))


@router.post("/dispatches/{did}/swap-requests")
def create_swap(did: int, body: SwapRequest, me: AuthPrincipal = Depends(require("dispatch.update"))):
    t = me.require_tenant()
    with db.transaction() as c:
        return envelope.created(swap_dto(request_swap(c, me, t, did, body)))


@router.get("/swap-requests")
def list_swaps(status: str | None = None, driverId: int | None = None, pageNumber: int = Query(1, ge=1),
               pageSize: int = Query(20, ge=1, le=100), me: AuthPrincipal = Depends(require("dispatch.read"))):
    where = (" WHERE (:t = 0 OR q.tenant_id = :t) AND (:st IS NULL OR q.status = :st) "
             "AND (:dr IS NULL OR q.from_driver_id = :dr OR q.to_driver_id = :dr)")
    p = {"t": me.tenant_id, "st": blank_to_none(status), "dr": driverId}
    with db.read_only() as c:
        total = int(db.scalar(c, "SELECT COUNT(*) FROM dbo.dispatch_swap_requests q" + where, **p) or 0)
        rows = db.rows(c, SWAP_SELECT + where + " " + db.page_clause(c.dialect.name, "q.created_at DESC, q.id DESC",
                                                                     paging.offset(pageNumber, pageSize), pageSize), **p)
    return envelope.page([swap_dto(r) for r in rows], total)


@router.post("/swap-requests/{sid}/approve")
def approve(sid: int, body: DecisionRequest | None = None, me: AuthPrincipal = Depends(require("dispatch.update"))):
    t = me.require_tenant()
    with db.transaction() as c:
        return envelope.ok(swap_dto(approve_swap(c, me, t, sid, body or DecisionRequest())))


@router.post("/swap-requests/{sid}/reject")
def reject(sid: int, body: DecisionRequest | None = None, me: AuthPrincipal = Depends(require("dispatch.update"))):
    t = me.require_tenant()
    with db.transaction() as c:
        return envelope.ok(swap_dto(reject_swap(c, me, t, sid, body.note if body else None)))
