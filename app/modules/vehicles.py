"""Vehicles (/api/v1/vehicles): registry of buses; a device is fitted to at most one vehicle."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import db
from ..common import audit, envelope, paging, times
from ..common.errors import ApiException, ErrorCode
from ..common.util import blank_to_none
from ..security.deps import require
from ..security.principal import AuthPrincipal

router = APIRouter(prefix="/api/v1/vehicles", tags=["vehicles"])
FROM = ("FROM dbo.vehicles v LEFT JOIN dbo.devices d ON d.tenant_id = v.tenant_id AND d.vehicle_id = v.id "
        "AND d.deleted_at IS NULL")
COLUMNS = ("SELECT v.id, v.tenant_id, v.vehicle_number, v.vehicle_type, v.make, v.model, v.year_of_manufacture, "
           "v.chassis_number, v.engine_number, v.color, v.status, v.remarks, v.passenger_capacity, d.id AS device_id, "
           "d.name AS device_name, d.terminal_no, v.created_at, v.updated_at " + FROM)


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


def _dto(r: dict) -> dict:
    dev = None if r["device_id"] is None else {"id": r["device_id"], "name": r["device_name"], "terminalNo": r["terminal_no"]}
    return {"id": r["id"], "vehicleNumber": r["vehicle_number"], "vehicleType": r["vehicle_type"], "make": r["make"],
            "model": r["model"], "yearOfManufacture": r["year_of_manufacture"], "chassisNumber": r["chassis_number"],
            "engineNumber": r["engine_number"], "color": r["color"], "status": r["status"], "remarks": r["remarks"],
            "passengerCapacity": r["passenger_capacity"], "deviceAssigned": dev is not None, "device": dev,
            "createdAt": _f(r["created_at"]), "updatedAt": _f(r["updated_at"])}


class VehicleRequest(BaseModel):
    vehicleNumber: str = Field(min_length=1, max_length=20)
    vehicleType: str | None = Field(None, max_length=50)
    make: str | None = Field(None, max_length=100)
    model: str | None = Field(None, max_length=100)
    yearOfManufacture: int | None = Field(None, ge=1900, le=2100)
    chassisNumber: str | None = Field(None, max_length=60)
    engineNumber: str | None = Field(None, max_length=60)
    color: str | None = Field(None, max_length=30)
    status: str | None = Field(None, pattern=r"^(ACTIVE|INACTIVE)$")
    remarks: str | None = Field(None, max_length=500)
    passengerCapacity: int | None = Field(None, ge=1, le=1000)


def _nb(s):
    return blank_to_none(s.strip() if s else None)


def _upper(s):
    t = _nb(s)
    return None if t is None else t.upper()


def _values(req: VehicleRequest) -> dict:
    if not req.vehicleNumber.strip():
        raise ApiException(ErrorCode.VALIDATION_FAILED, "vehicleNumber must not be blank")
    if req.yearOfManufacture is not None and req.yearOfManufacture > times.today_utc().year + 1:
        raise ApiException(ErrorCode.INVALID_VALUE, "yearOfManufacture cannot be in the future")
    return {"vehicle_number": req.vehicleNumber.strip().upper(), "vehicle_type": _nb(req.vehicleType),
            "make": _nb(req.make), "model": _nb(req.model), "year_of_manufacture": req.yearOfManufacture,
            "chassis_number": _upper(req.chassisNumber), "engine_number": _upper(req.engineNumber),
            "color": _nb(req.color), "status": req.status or "ACTIVE", "remarks": _nb(req.remarks),
            "passenger_capacity": req.passengerCapacity}


def _snap(v: dict) -> dict:
    return {"vehicleNumber": v["vehicle_number"], "vehicleType": v["vehicle_type"], "status": v["status"]}


def _load(conn, tenant_id: int, vid: int) -> dict:
    r = db.one(conn, COLUMNS + " WHERE (:t = 0 OR v.tenant_id = :t) AND v.id = :id AND v.deleted_at IS NULL", t=tenant_id, id=vid)
    if not r:
        raise ApiException.not_found("Vehicle")
    return r


def _duplicate():
    return ApiException(ErrorCode.DUPLICATE, "A vehicle with this number is already registered")


def _search(conn, tenant_id, keyword, status, vtype, assigned, page, size) -> tuple[list[dict], int]:
    kw = _nb(keyword.lower() if keyword else None)
    where = (" WHERE (:t = 0 OR v.tenant_id = :t) AND v.deleted_at IS NULL AND (:st IS NULL OR v.status = :st) "
             "AND (:ty IS NULL OR v.vehicle_type = :ty) AND (:a IS NULL OR (:a = 1 AND d.id IS NOT NULL) "
             "OR (:a = 0 AND d.id IS NULL)) AND (:kw IS NULL OR LOWER(v.vehicle_number) LIKE :kw OR LOWER(v.make) LIKE :kw "
             "OR LOWER(v.model) LIKE :kw OR LOWER(v.chassis_number) LIKE :kw OR LOWER(v.engine_number) LIKE :kw)")
    p = {"t": tenant_id, "st": _nb(status), "ty": _nb(vtype), "a": None if assigned is None else int(assigned),
         "kw": None if kw is None else f"%{kw}%"}
    total = int(db.scalar(conn, "SELECT COUNT(*) " + FROM + where, **p) or 0)
    rows = db.rows(conn, COLUMNS + where + " " + db.page_clause(conn.dialect.name, "v.vehicle_number, v.id",
                                                                paging.offset(page, size), size), **p)
    return rows, total


@router.post("")
def create(body: VehicleRequest, me: AuthPrincipal = Depends(require("vehicle.create"))):
    t = me.require_tenant()
    v = _values(body)
    with db.transaction() as c:
        if db.one(c, "SELECT id FROM dbo.vehicles WHERE tenant_id = :t AND vehicle_number = :n", t=t, n=v["vehicle_number"]):
            raise _duplicate()
        now = times.to_db(times.now())
        vid = db.insert_returning_id(c, "vehicles", {**v, "tenant_id": t, "created_at": now, "updated_at": now})
        audit.record(c, t, me.user_id, "VEHICLE_CREATE", "VEHICLE", vid, None, _snap(v))
        return envelope.created(_dto(_load(c, t, vid)))


@router.get("/summary")
def summary(keyword: str | None = None, vehicleType: str | None = None, pageNumber: int = Query(1, ge=1),
            pageSize: int = Query(20, ge=1, le=100), me: AuthPrincipal = Depends(require("vehicle.read"))):
    kw = _nb(keyword.lower() if keyword else None)
    where = (" WHERE (:t = 0 OR v.tenant_id = :t) AND v.deleted_at IS NULL AND (:ty IS NULL OR v.vehicle_type = :ty) "
             "AND (:kw IS NULL OR LOWER(v.vehicle_number) LIKE :kw)")
    p = {"t": me.tenant_id, "ty": _nb(vehicleType), "kw": None if kw is None else f"%{kw}%"}
    with db.read_only() as c:
        total = int(db.scalar(c, "SELECT COUNT(*) FROM dbo.vehicles v" + where, **p) or 0)
        rows = db.rows(c, "SELECT v.id, v.vehicle_number, v.tenant_id, v.vehicle_type FROM dbo.vehicles v" + where + " "
                       + db.page_clause(c.dialect.name, "v.vehicle_number, v.id", paging.offset(pageNumber, pageSize),
                                        pageSize), **p)
    return envelope.page([{"vehicleId": r["id"], "vehicleNo": r["vehicle_number"], "tenantId": r["tenant_id"],
                           "vehicleType": r["vehicle_type"]} for r in rows], total)


@router.get("/available")
def available(keyword: str | None = None, pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
              me: AuthPrincipal = Depends(require("vehicle.read"))):
    with db.read_only() as c:
        rows, total = _search(c, me.tenant_id, keyword, "ACTIVE", None, False, pageNumber, pageSize)
    return envelope.page([_dto(r) for r in rows], total)


@router.get("")
def list_vehicles(keyword: str | None = None, status: str | None = None, vehicleType: str | None = None,
                  assigned: bool | None = None, pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
                  me: AuthPrincipal = Depends(require("vehicle.read"))):
    with db.read_only() as c:
        rows, total = _search(c, me.tenant_id, keyword, status, vehicleType, assigned, pageNumber, pageSize)
    return envelope.page([_dto(r) for r in rows], total)


@router.get("/{vid}")
def get_vehicle(vid: int, me: AuthPrincipal = Depends(require("vehicle.read"))):
    with db.read_only() as c:
        return envelope.ok(_dto(_load(c, me.tenant_id, vid)))


@router.put("/{vid}")
def update(vid: int, body: VehicleRequest, me: AuthPrincipal = Depends(require("vehicle.update"))):
    t = me.require_tenant()
    v = _values(body)
    with db.transaction() as c:
        before = _load(c, t, vid)
        if db.one(c, "SELECT id FROM dbo.vehicles WHERE tenant_id = :t AND vehicle_number = :n AND id <> :i",
                  t=t, n=v["vehicle_number"], i=vid):
            raise _duplicate()
        sets = ", ".join(f"{k} = :{k}" for k in v)
        db.execute(c, f"UPDATE dbo.vehicles SET {sets}, updated_at = :_now WHERE tenant_id = :_t AND id = :_id "
                      "AND deleted_at IS NULL", _now=times.to_db(times.now()), _t=t, _id=vid, **v)
        audit.record(c, t, me.user_id, "VEHICLE_UPDATE", "VEHICLE", vid,
                     {"vehicleNumber": before["vehicle_number"], "vehicleType": before["vehicle_type"],
                      "status": before["status"]}, _snap(v))
        return envelope.ok(_dto(_load(c, t, vid)))


@router.delete("/{vid}")
def delete(vid: int, me: AuthPrincipal = Depends(require("vehicle.delete"))):
    t = me.require_tenant()
    with db.transaction() as c:
        r = _load(c, t, vid)
        if r["device_id"] is not None:
            raise ApiException(ErrorCode.RESOURCE_IN_USE,
                               f"Vehicle {r['vehicle_number']} has device {r['device_name']} ({r['terminal_no']}) fitted; "
                               "unlink or delete the device first")
        now = times.to_db(times.now())
        db.execute(c, "UPDATE dbo.vehicles SET deleted_at = :n, updated_at = :n WHERE tenant_id = :t AND id = :i "
                      "AND deleted_at IS NULL", n=now, t=t, i=vid)
        audit.record(c, t, me.user_id, "VEHICLE_DELETE", "VEHICLE", vid, {"vehicleNumber": r["vehicle_number"]}, None)
    return envelope.ok(None)
