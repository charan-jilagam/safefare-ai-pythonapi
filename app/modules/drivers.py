"""Drivers and driver-to-device assignments (/api/v1/drivers, /api/v1/devices/{id}/driver-assignments)."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import db
from ..common import audit, envelope, paging, times
from ..common.errors import ApiException, ErrorCode
from ..common.util import blank_to_none
from ..security.deps import require
from ..security.principal import AuthPrincipal

router = APIRouter(prefix="/api/v1", tags=["drivers"])
LICENCE_WARNING_DAYS = 30
OPEN_END = dt.datetime(9999, 1, 1)
COLUMNS = ("SELECT id, tenant_id, user_id, name, licence_no, licence_class, licence_issued_on, licence_expires_on, "
           "ic_card_no, phone, email, gender, address, date_of_birth, emergency_contact_name, emergency_contact_phone, "
           "hired_on, remark, status, created_at, updated_at FROM dbo.drivers")
ASSIGN = ("SELECT x.id, x.device_id, d.name AS device_name, d.terminal_no, x.driver_id, r.name AS driver_name, "
          "x.assigned_from, x.assigned_to, x.source FROM dbo.device_driver_assignments x "
          "JOIN dbo.devices d ON d.id = x.device_id JOIN dbo.drivers r ON r.id = x.driver_id")


def to_date(v) -> dt.date | None:
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    return dt.date.fromisoformat(str(v)[:10])


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


# ---- shared with dispatch / workforce / driver app ----------------------------------------------------
def load_driver(conn, tenant_id: int, driver_id: int) -> dict:
    r = db.one(conn, COLUMNS + " WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND deleted_at IS NULL", t=tenant_id, id=driver_id)
    if not r:
        raise ApiException.not_found("Driver")
    return r


def driver_by_user(conn, tenant_id: int, user_id: int) -> dict | None:
    return db.one(conn, COLUMNS + " WHERE (:t = 0 OR tenant_id = :t) AND user_id = :u AND deleted_at IS NULL",
                  t=tenant_id, u=user_id)


def load_device(conn, tenant_id: int, device_id: int) -> dict:
    d = db.one(conn, "SELECT id, tenant_id, name, terminal_no FROM dbo.devices WHERE (:t = 0 OR tenant_id = :t) "
                     "AND id = :id AND deleted_at IS NULL", t=tenant_id, id=device_id)
    if not d:
        raise ApiException.not_found("Device")
    return d


def current_of_driver(conn, tenant_id: int, driver_id: int, at: dt.datetime) -> dict | None:
    return db.one(conn, ASSIGN + " WHERE (:t = 0 OR x.tenant_id = :t) AND x.driver_id = :id AND x.assigned_from <= :at "
                                 "AND (x.assigned_to IS NULL OR x.assigned_to > :at) ORDER BY x.assigned_from DESC",
                  t=tenant_id, id=driver_id, at=times.to_db(at))


def current_of_device(conn, tenant_id: int, device_id: int, at: dt.datetime) -> dict | None:
    return db.one(conn, ASSIGN + " WHERE (:t = 0 OR x.tenant_id = :t) AND x.device_id = :id AND x.assigned_from <= :at "
                                 "AND (x.assigned_to IS NULL OR x.assigned_to > :at) ORDER BY x.assigned_from DESC",
                  t=tenant_id, id=device_id, at=times.to_db(at))


def licence(r: dict) -> dict:
    exp = to_date(r["licence_expires_on"])
    issued = to_date(r["licence_issued_on"])
    if exp is None:
        return {"number": r["licence_no"], "licenceClass": r["licence_class"], "issuedOn": issued, "expiresOn": None,
                "status": "MISSING" if r["licence_no"] is None else "VALID", "daysToExpiry": None}
    days = (exp - times.today_utc()).days
    status = "EXPIRED" if days < 0 else "EXPIRING" if days <= LICENCE_WARNING_DAYS else "VALID"
    return {"number": r["licence_no"], "licenceClass": r["licence_class"], "issuedOn": issued, "expiresOn": exp,
            "status": status, "daysToExpiry": days}


def assignment_dto(r: dict | None) -> dict | None:
    if r is None:
        return None
    now = times.now()
    frm, to = times.as_utc(r["assigned_from"]), times.as_utc(r["assigned_to"])
    return {"id": r["id"], "deviceId": r["device_id"], "deviceName": r["device_name"], "terminalNo": r["terminal_no"],
            "driverId": r["driver_id"], "driverName": r["driver_name"], "assignedFrom": _f(frm), "assignedTo": _f(to),
            "source": r["source"], "active": frm <= now and (to is None or to > now)}


def driver_dto(r: dict, current: dict | None) -> dict:
    return {"id": r["id"], "userId": r["user_id"], "name": r["name"], "status": r["status"], "phone": r["phone"],
            "email": r["email"], "gender": r["gender"], "address": r["address"], "dateOfBirth": to_date(r["date_of_birth"]),
            "emergencyContactName": r["emergency_contact_name"], "emergencyContactPhone": r["emergency_contact_phone"],
            "hiredOn": to_date(r["hired_on"]), "icCardNo": r["ic_card_no"], "remark": r["remark"], "licence": licence(r),
            "currentAssignment": assignment_dto(current), "createdAt": _f(r["created_at"]), "updatedAt": _f(r["updated_at"])}


# ---- requests ---------------------------------------------------------------------------------------------
class DriverRequest(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    userId: int | None = None
    licenceNo: str | None = Field(None, max_length=60)
    licenceClass: str | None = Field(None, max_length=30)
    licenceIssuedOn: dt.date | None = None
    licenceExpiresOn: dt.date | None = None
    icCardNo: str | None = Field(None, max_length=60)
    phone: str | None = Field(None, max_length=30)
    email: str | None = Field(None, max_length=320, pattern=r"^[^@\s]+@[^@\s]+$")
    gender: str | None = Field(None, pattern=r"^[MFU]$")
    address: str | None = Field(None, max_length=500)
    dateOfBirth: dt.date | None = None
    emergencyContactName: str | None = Field(None, max_length=150)
    emergencyContactPhone: str | None = Field(None, max_length=30)
    hiredOn: dt.date | None = None
    remark: str | None = Field(None, max_length=500)
    status: str | None = Field(None, pattern=r"^(ACTIVE|INACTIVE)$")


class AssignRequest(BaseModel):
    deviceId: int
    from_: dt.datetime | None = Field(None, alias="from")
    to: dt.datetime | None = None
    replaceCurrent: bool | None = None

    model_config = {"populate_by_name": True}


class EndAssignment(BaseModel):
    at: dt.datetime | None = None


def _values(conn, tenant_id: int, driver_id, req: DriverRequest) -> dict:
    if req.userId is not None:
        if not db.one(conn, "SELECT id FROM dbo.users WHERE id = :u AND tenant_id = :t AND deleted_at IS NULL",
                      u=req.userId, t=tenant_id):
            raise ApiException(ErrorCode.INVALID_REFERENCE, "Unknown userId")
        if db.one(conn, "SELECT id FROM dbo.drivers WHERE (:t = 0 OR tenant_id = :t) AND user_id = :u AND deleted_at IS NULL "
                        "AND (:ex IS NULL OR id <> :ex)", t=tenant_id, u=req.userId, ex=driver_id):
            raise ApiException(ErrorCode.DUPLICATE, "The user is already linked to another driver")
    if req.licenceIssuedOn and req.licenceExpiresOn and req.licenceExpiresOn < req.licenceIssuedOn:
        raise ApiException(ErrorCode.INVALID_VALUE, "licenceExpiresOn must not be before licenceIssuedOn")
    nb = lambda s: blank_to_none(s.strip() if s else None)  # noqa: E731
    return {"user_id": req.userId, "name": req.name.strip(), "licence_no": nb(req.licenceNo),
            "licence_class": nb(req.licenceClass), "licence_issued_on": req.licenceIssuedOn,
            "licence_expires_on": req.licenceExpiresOn, "ic_card_no": nb(req.icCardNo), "phone": nb(req.phone),
            "email": nb(req.email), "gender": req.gender or "U", "address": nb(req.address),
            "date_of_birth": req.dateOfBirth, "emergency_contact_name": nb(req.emergencyContactName),
            "emergency_contact_phone": nb(req.emergencyContactPhone), "hired_on": req.hiredOn, "remark": nb(req.remark),
            "status": req.status or "ACTIVE"}


def _snapshot(r: DriverRequest) -> dict:
    return {"name": r.name, "status": r.status or "ACTIVE", "licenceExpiresOn": str(r.licenceExpiresOn)}


# ---- endpoints --------------------------------------------------------------------------------------------
@router.get("/drivers")
def list_drivers(keyword: str | None = None, status: str | None = None, pageNumber: int = Query(1, ge=1),
                 pageSize: int = Query(20, ge=1, le=100), me: AuthPrincipal = Depends(require("driver.read"))):
    kw = blank_to_none(keyword.strip().lower() if keyword else None)
    where = (" WHERE (:t = 0 OR tenant_id = :t) AND deleted_at IS NULL AND (:st IS NULL OR status = :st) "
             "AND (:kw IS NULL OR LOWER(name) LIKE :kw OR phone LIKE :kw OR LOWER(licence_no) LIKE :kw "
             "OR LOWER(ic_card_no) LIKE :kw OR LOWER(email) LIKE :kw)")
    p = {"t": me.tenant_id, "st": blank_to_none(status), "kw": None if kw is None else f"%{kw}%"}
    with db.read_only() as c:
        total = int(db.scalar(c, "SELECT COUNT(*) FROM dbo.drivers" + where, **p) or 0)
        rows = db.rows(c, COLUMNS + where + " " + db.page_clause(c.dialect.name, "name, id",
                                                                 paging.offset(pageNumber, pageSize), pageSize), **p)
        now = times.now()
        return envelope.page([driver_dto(r, current_of_driver(c, me.tenant_id, r["id"], now)) for r in rows], total)


@router.get("/drivers/licence-expiries")
def licence_expiries(withinDays: int = Query(30, ge=0, le=365), me: AuthPrincipal = Depends(require("driver.read"))):
    until = times.today_utc() + dt.timedelta(days=withinDays)
    with db.read_only() as c:
        rows = db.rows(c, COLUMNS + " WHERE (:t = 0 OR tenant_id = :t) AND deleted_at IS NULL AND licence_expires_on IS NOT NULL "
                                    "AND licence_expires_on <= :u ORDER BY licence_expires_on, name", t=me.tenant_id, u=until)
    return envelope.listing([driver_dto(r, None) for r in rows])


@router.get("/drivers/{did}")
def get_driver(did: int, me: AuthPrincipal = Depends(require("driver.read"))):
    with db.read_only() as c:
        r = load_driver(c, me.tenant_id, did)
        return envelope.ok(driver_dto(r, current_of_driver(c, me.tenant_id, did, times.now())))


@router.post("/drivers")
def create_driver(body: DriverRequest, me: AuthPrincipal = Depends(require("driver.create"))):
    t = me.require_tenant()
    with db.transaction() as c:
        v = _values(c, t, None, body)
        v.update(tenant_id=t, created_at=times.to_db(times.now()), updated_at=times.to_db(times.now()))
        did = db.insert_returning_id(c, "drivers", v)
        audit.record(c, t, me.user_id, "DRIVER_CREATE", "DRIVER", did, None, _snapshot(body))
        return envelope.created(driver_dto(load_driver(c, t, did), None))


@router.put("/drivers/{did}")
def update_driver(did: int, body: DriverRequest, me: AuthPrincipal = Depends(require("driver.update"))):
    with db.transaction() as c:
        before = load_driver(c, me.tenant_id, did)
        t = before["tenant_id"]
        v = _values(c, t, did, body)
        sets = ", ".join(f"{k} = :{k}" for k in v)
        db.execute(c, f"UPDATE dbo.drivers SET {sets}, updated_at = :_now WHERE id = :_id", _id=did,
                   _now=times.to_db(times.now()), **v)
        audit.record(c, t, me.user_id, "DRIVER_UPDATE", "DRIVER", did,
                     {"name": before["name"], "status": before["status"]}, _snapshot(body))
        return envelope.ok(driver_dto(load_driver(c, t, did), current_of_driver(c, t, did, times.now())))


@router.delete("/drivers/{did}")
def delete_driver(did: int, me: AuthPrincipal = Depends(require("driver.delete"))):
    with db.transaction() as c:
        r = load_driver(c, me.tenant_id, did)
        t = r["tenant_id"]
        if int(db.scalar(c, "SELECT COUNT(*) FROM dbo.dispatches WHERE tenant_id = :t AND driver_id = :d "
                            "AND status IN ('ASSIGNED','ACCEPTED','IN_PROGRESS')", t=t, d=did) or 0) > 0:
            raise ApiException(ErrorCode.RESOURCE_IN_USE, "The driver has open dispatches; reassign or cancel them first")
        now = times.to_db(times.now())
        db.execute(c, "UPDATE dbo.device_driver_assignments SET assigned_to = :n WHERE tenant_id = :t AND driver_id = :d "
                      "AND assigned_from < :n AND (assigned_to IS NULL OR assigned_to > :n)", n=now, t=t, d=did)
        db.execute(c, "UPDATE dbo.drivers SET deleted_at = :n, updated_at = :n WHERE tenant_id = :t AND id = :d",
                   n=now, t=t, d=did)
        audit.record(c, t, me.user_id, "DRIVER_DELETE", "DRIVER", did, {"name": r["name"]}, None)
    return envelope.ok(None)


@router.get("/drivers/{did}/assignments")
def driver_assignments(did: int, me: AuthPrincipal = Depends(require("driver.read"))):
    with db.read_only() as c:
        load_driver(c, me.tenant_id, did)
        rows = db.rows(c, ASSIGN + " WHERE (:t = 0 OR x.tenant_id = :t) AND x.driver_id = :id ORDER BY x.assigned_from DESC",
                       t=me.tenant_id, id=did)
    return envelope.listing([assignment_dto(r) for r in rows])


@router.get("/devices/{dev}/driver-assignments")
def device_assignments(dev: int, me: AuthPrincipal = Depends(require("driver.read"))):
    with db.read_only() as c:
        load_device(c, me.tenant_id, dev)
        rows = db.rows(c, ASSIGN + " WHERE (:t = 0 OR x.tenant_id = :t) AND x.device_id = :id ORDER BY x.assigned_from DESC",
                       t=me.tenant_id, id=dev)
    return envelope.listing([assignment_dto(r) for r in rows])


def _overlapping(c, t, device_id, driver_id, frm, to):
    return db.rows(c, ASSIGN + " WHERE (:t = 0 OR x.tenant_id = :t) AND (x.device_id = :dev OR x.driver_id = :drv) "
                                "AND x.assigned_from < :to AND (x.assigned_to IS NULL OR x.assigned_to > :frm) "
                                "ORDER BY x.assigned_from", t=t, dev=device_id, drv=driver_id, frm=times.to_db(frm),
                   to=times.to_db(to) if to else OPEN_END)


@router.post("/drivers/{did}/assignments")
def assign(did: int, body: AssignRequest, me: AuthPrincipal = Depends(require("driver.update"))):
    with db.transaction() as c:
        driver = load_driver(c, me.tenant_id, did)
        t = driver["tenant_id"]
        if driver["status"] != "ACTIVE":
            raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "Only active drivers can be assigned to a vehicle")
        device = load_device(c, t, body.deviceId)
        frm = times.now() if body.from_ is None else times.millis(times.as_utc(body.from_))
        to = None if body.to is None else times.millis(times.as_utc(body.to))
        if to is not None and not to > frm:
            raise ApiException(ErrorCode.INVALID_VALUE, "to must be after from")
        ov = _overlapping(c, t, device["id"], did, frm, to)
        if (to is None and len(ov) == 1 and ov[0]["device_id"] == device["id"] and ov[0]["driver_id"] == did
                and ov[0]["assigned_to"] is None and not times.as_utc(ov[0]["assigned_from"]) > frm):
            return envelope.created(assignment_dto(ov[0]))        # already assigned the same way: idempotent
        if ov:
            replaceable = all(times.as_utc(a["assigned_from"]) < frm for a in ov)
            if not body.replaceCurrent or not replaceable:
                desc = "; ".join(f"{a['driver_name']} on {a['device_name']} from {_f(a['assigned_from'])}" for a in ov)
                raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "Assignment overlaps: " + desc +
                                   ("" if not replaceable else " (send replaceCurrent=true to end them)"))
            for a in ov:
                db.execute(c, "UPDATE dbo.device_driver_assignments SET assigned_to = :at WHERE tenant_id = :t AND id = :id",
                           at=times.to_db(frm), t=t, id=a["id"])
        aid = db.insert_returning_id(c, "device_driver_assignments", {
            "tenant_id": t, "device_id": device["id"], "driver_id": did, "assigned_from": times.to_db(frm),
            "assigned_to": times.to_db(to), "source": "MANUAL", "created_at": times.to_db(times.now())})
        audit.record(c, t, me.user_id, "DRIVER_ASSIGN", "DRIVER", did, None,
                     {"assignmentId": aid, "deviceId": device["id"], "from": frm.isoformat()})
        return envelope.created(assignment_dto(db.one(c, ASSIGN + " WHERE x.id = :i", i=aid)))


@router.post("/drivers/{did}/assignments/{aid}/end")
def end_assignment(did: int, aid: int, body: EndAssignment | None = None,
                   me: AuthPrincipal = Depends(require("driver.update"))):
    with db.transaction() as c:
        a = db.one(c, ASSIGN + " WHERE (:t = 0 OR x.tenant_id = :t) AND x.id = :i", t=me.tenant_id, i=aid)
        if not a or a["driver_id"] != did:
            raise ApiException.not_found("Assignment")
        t = db.scalar(c, "SELECT tenant_id FROM dbo.device_driver_assignments WHERE id = :i", i=aid)
        at = body.at if body and body.at else None
        end = times.now() if at is None else times.millis(times.as_utc(at))
        if not end > times.as_utc(a["assigned_from"]):
            raise ApiException(ErrorCode.INVALID_VALUE, "The end time must be after the assignment start")
        if a["assigned_to"] is not None and not times.as_utc(a["assigned_to"]) > end:
            raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "The assignment has already ended")
        db.execute(c, "UPDATE dbo.device_driver_assignments SET assigned_to = :at WHERE id = :i", at=times.to_db(end), i=aid)
        audit.record(c, t, me.user_id, "DRIVER_UNASSIGN", "DRIVER", did, None,
                     {"assignmentId": aid, "at": end.isoformat()})
        return envelope.ok(assignment_dto(db.one(c, ASSIGN + " WHERE x.id = :i", i=aid)))
