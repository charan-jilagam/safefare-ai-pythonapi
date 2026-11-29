"""Devices (BSJ 1.x), groups (2.x), asset tree (2.6) and renewals (7.1): vendor-first reads, vendor-then-local writes."""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field

from .. import db
from ..common import audit, envelope, paging, times
from ..common.errors import ApiException, ErrorCode
from ..common.util import blank_to_none, in_clause, jlist, lower_like, truncate, require_linked
from ..config import get_settings
from ..security.deps import require
from ..security.principal import AuthPrincipal
from ..vendor import first
from ..vendor.api import bsj
from ..vendor.first import Local, require_write_success
from ..vendor.status import VendorResult
from ..vendor.times import VendorTimes
from . import devices_repo, vendor_users

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["assets"])
TERMINAL_NO = re.compile(r"^[0-9A-Za-z]{11,20}$")
CAMERA_LINES = re.compile(r"^\[[0-9, ]*]$")


def _vt() -> VendorTimes:
    return VendorTimes(get_settings().vendor_time_zone)


# =============================================================================================== groups
def group_dto(g: dict) -> dict:
    return {"id": g["id"], "vendorGroupId": g["vendor_group_id"], "name": g["name"], "email": g["email"],
            "phone": g["phone"], "syncedAt": g["synced_at"]}


def _vendor_group_dto(g: dict, id_=None) -> dict:
    return {"id": id_, "vendorGroupId": g.get("groupId"), "name": g.get("groupName"), "email": g.get("email"),
            "phone": g.get("phone"), "syncedAt": None}


def upsert_group(conn, tenant_id: int, vendor_group_id: int, name=None, email=None, phone=None) -> dict:
    now = times.to_db(times.now())
    g = db.one(conn, "SELECT * FROM dbo.device_groups WHERE tenant_id = :t AND vendor_group_id = :v", t=tenant_id,
               v=vendor_group_id)
    if g is None:
        gid = db.insert_returning_id(conn, "device_groups", {
            "tenant_id": tenant_id, "vendor_group_id": vendor_group_id, "name": f"Group {vendor_group_id}",
            "created_at": now, "updated_at": now})
        g = db.one(conn, "SELECT * FROM dbo.device_groups WHERE id = :id", id=gid)
    if name and name.strip():
        g["name"] = truncate(name, 150)
    if email is not None:
        g["email"] = truncate(email, 200)
    if phone is not None:
        g["phone"] = truncate(phone, 30)
    db.execute(conn, "UPDATE dbo.device_groups SET name=:n, email=:e, phone=:p, deleted_at=NULL, synced_at=:now, "
                     "updated_at=:now WHERE id=:id", n=g["name"], e=g["email"], p=g["phone"], now=now, id=g["id"])
    g["synced_at"] = now
    return g


def load_group(conn, tenant_id: int, gid: int) -> dict:
    g = db.one(conn, "SELECT * FROM dbo.device_groups WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND deleted_at IS NULL",
               t=tenant_id, id=gid)
    if not g:
        raise ApiException.not_found("Group")
    return g


def _active_groups(conn, tenant_id: int) -> list[dict]:
    return db.rows(conn, "SELECT * FROM dbo.device_groups WHERE (:t = 0 OR tenant_id = :t) AND deleted_at IS NULL "
                         "ORDER BY name, id", t=tenant_id)


def list_groups(tenant_id: int):
    result = bsj.list_groups(tenant_id)

    def persist(data):
        with db.transaction() as c:
            out = [group_dto(upsert_group(c, tenant_id, g["groupId"], g.get("groupName"), g.get("email"), g.get("phone")))
                   for g in data if g.get("groupId") is not None]
        return sorted(out, key=lambda x: (x["name"] or "").lower())

    def local():
        with db.read_only() as c:
            rows = [group_dto(g) for g in _active_groups(c, tenant_id)]
        return Local(rows, not rows, max((r["syncedAt"] for r in rows if r["syncedAt"]), default=None, key=times.as_utc))

    return first.read(result, lambda d: len(d) == 0, persist,
                      lambda d: [_vendor_group_dto(g) for g in d if g.get("groupId") is not None], local)


@router.get("/groups")
def groups_list(me: AuthPrincipal = Depends(require("group.read"))):
    s = list_groups(me.tenant_id)
    return envelope.sourced(s.data, len(s.data), s.info)


@router.get("/groups/{gid}")
def groups_get(gid: int, me: AuthPrincipal = Depends(require("group.read"))):
    t = me.tenant_id
    with db.read_only() as c:
        local = load_group(c, t, gid)
    result = (VendorResult.not_linked() if local["vendor_group_id"] is None
              else bsj.get_group(t, local["vendor_group_id"]))

    def persist(g):
        with db.transaction() as c:
            return group_dto(upsert_group(c, t, g["groupId"], g.get("groupName"), g.get("email"), g.get("phone")))
    s = first.read(result, lambda g: g.get("groupId") is None, persist, lambda g: _vendor_group_dto(g, gid),
                   lambda: Local(group_dto(local), False, times.as_utc(local["synced_at"])))
    return envelope.sourced(s.data, s.total, s.info)


class GroupRequest(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    email: str | None = Field(None, max_length=200, pattern=r"^[^@\s]+@[^@\s]+$")
    phone: str | None = Field(None, pattern=r"^[+0-9 ()-]{5,30}$")


@router.post("/groups")
def groups_create(body: GroupRequest, me: AuthPrincipal = Depends(require("group.create"))):
    t = me.tenant_id
    name = body.name.strip()
    require_write_success(bsj.add_group(t, {k: v for k, v in {
        "groupName": name, "email": blank_to_none(body.email), "phone": blank_to_none(body.phone)}.items() if v}))
    listed = bsj.list_groups(t)
    created = None
    if listed.is_success and listed.data:
        with db.read_only() as c:
            known = {r["vendor_group_id"] for r in db.rows(c, "SELECT vendor_group_id FROM dbo.device_groups "
                                                              "WHERE tenant_id = :t", t=t)}
        cands = [g for g in listed.data if g.get("groupId") is not None and g.get("groupName") == name
                 and g["groupId"] not in known]
        created = cands[0] if len(cands) == 1 else None
    with db.transaction() as c:
        if created is None:
            audit.record(c, t, me.user_id, "GROUP_CREATE", "DEVICE_GROUP", None, None, body.model_dump())
            return envelope.accepted(None, {"syncPending": True})
        g = upsert_group(c, t, created["groupId"], created.get("groupName"), created.get("email"), created.get("phone"))
        if not me.is_platform:
            db.execute(c, "UPDATE dbo.device_groups SET owner_user_id = :u WHERE id = :id", u=me.user_id, id=g["id"])
        audit.record(c, t, me.user_id, "GROUP_CREATE", "DEVICE_GROUP", g["id"], None, body.model_dump())
        return envelope.created(group_dto(g))


@router.put("/groups/{gid}")
def groups_update(gid: int, body: GroupRequest, me: AuthPrincipal = Depends(require("group.update"))):
    t = me.tenant_id
    with db.read_only() as c:
        local = load_group(c, t, gid)
    vid = require_linked(local["vendor_group_id"])
    require_write_success(bsj.modify_group(t, {k: v for k, v in {
        "groupId": vid, "groupName": body.name.strip(), "email": blank_to_none(body.email),
        "phone": blank_to_none(body.phone)}.items() if v is not None}))
    with db.transaction() as c:
        now = times.to_db(times.now())
        db.execute(c, "UPDATE dbo.device_groups SET name=:n, email=:e, phone=:p, synced_at=:now, updated_at=:now WHERE id=:id",
                   n=body.name.strip(), e=blank_to_none(body.email), p=blank_to_none(body.phone), now=now, id=gid)
        audit.record(c, t, me.user_id, "GROUP_UPDATE", "DEVICE_GROUP", gid, None, body.model_dump())
        return envelope.ok(group_dto(load_group(c, t, gid)))


@router.delete("/groups/{gid}")
def groups_delete(gid: int, cascadeDevices: bool = False, me: AuthPrincipal = Depends(require("group.delete"))):
    t = me.tenant_id
    with db.read_only() as c:
        local = load_group(c, t, gid)
        n = db.scalar(c, "SELECT COUNT(*) FROM dbo.devices WHERE (:t = 0 OR tenant_id = :t) AND group_id = :g AND "
                         "deleted_at IS NULL", t=t, g=gid)
    vid = require_linked(local["vendor_group_id"])
    if not cascadeDevices and n > 0:
        raise ApiException(ErrorCode.GROUP_HAS_DEVICES)
    require_write_success(bsj.remove_groups(t, vid))
    with db.transaction() as c:
        now = times.to_db(times.now())
        removed = db.execute(c, "UPDATE dbo.devices SET deleted_at = :now WHERE (:t = 0 OR tenant_id = :t) AND "
                                "group_id = :g AND deleted_at IS NULL", now=now, t=t, g=gid)
        db.execute(c, "UPDATE dbo.device_groups SET deleted_at = :now WHERE id = :id", now=now, id=gid)
        audit.record(c, t, me.user_id, "GROUP_DELETE", "DEVICE_GROUP", gid, {"vendorGroupId": vid},
                     {"devicesDeleted": removed})
    return envelope.ok(None)


# =============================================================================================== devices
def device_dto(d: dict) -> dict:
    return {"id": d["id"], "vendorVehicleId": d["vendor_vehicle_id"], "vehicleId": d.get("vehicle_id"),
            "groupId": d["group_id"], "name": d["name"], "terminalNo": d["terminal_no"], "modelId": d.get("model_id"),
            "protocolCode": d.get("protocol_code") or 0, "objectTypeId": d.get("object_type_id"),
            "plateColor": d.get("plate_color"), "simNumber": d.get("sim_number"),
            "cameraCount": d.get("camera_count") or 0, "cameraLines": jlist(d.get("camera_lines")),
            "frameNo": d.get("frame_no"), "remark": d.get("remark"), "activatedAt": d.get("activated_at"),
            "expiresAt": d.get("expires_at"), "insuranceDueAt": d.get("insurance_due_at"),
            "maintenanceDueAt": d.get("maintenance_due_at"),
            "driver": {"name": d.get("driver_name"), "card": d.get("driver_card"), "phone": d.get("driver_phone"),
                       "gender": d.get("driver_gender"), "drivingLicense": d.get("driving_license"),
                       "remark": d.get("driver_remark")},
            "terminal": {"iccid": d.get("iccid"), "model": d.get("terminal_model"),
                         "hardwareVersion": d.get("hardware_version"), "firmwareVersion": d.get("firmware_version"),
                         "syncedAt": d.get("properties_synced_at")},
            "vendorCreatedAt": d.get("vendor_created_at"), "vendorUpdatedAt": d.get("vendor_updated_at"),
            "syncedAt": d.get("synced_at")}


def _unsaved(v: dict) -> dict:
    return {"id": None, "vendorVehicleId": v.get("vehicleId"), "vehicleId": None, "groupId": None, "name": v.get("plate"),
            "terminalNo": v.get("terminalNo"), "modelId": None, "protocolCode": v.get("protocol") or 0,
            "objectTypeId": v.get("vehicleType"), "plateColor": v.get("plateColor"), "simNumber": v.get("sim"),
            "cameraCount": v.get("cameraNum") or 0, "cameraLines": jlist(v.get("cameraLine")),
            "frameNo": v.get("frameNo"), "remark": v.get("remark"), "activatedAt": None, "expiresAt": None,
            "insuranceDueAt": None, "maintenanceDueAt": None,
            "driver": {"name": v.get("driverName"), "card": v.get("driverCard"), "phone": v.get("driverPhone"),
                       "gender": v.get("driverGender"), "drivingLicense": v.get("drivingLicense"),
                       "remark": v.get("driverRemark")},
            "terminal": None, "vendorCreatedAt": None, "vendorUpdatedAt": None, "syncedAt": None}


def _model_id(conn, terminal_type: str) -> int:
    name = truncate(terminal_type, 60)
    mid = db.scalar(conn, "SELECT id FROM dbo.device_models WHERE name = :n", n=name)
    if mid is None:
        mid = db.insert_returning_id(conn, "device_models", {"name": name})
    return mid


def upsert_vehicle(conn, tenant_id: int, v: dict) -> dict | None:
    """AssetSync.upsertVehicle: store one vendor vehicle (device) and its group/model/protocol."""
    vt = _vt()
    tno = v.get("terminalNo")
    if v.get("vehicleId") is None or v.get("groupId") is None or not tno or not TERMINAL_NO.match(tno):
        log.warning("Skipping vendor vehicle %s: missing id/group or invalid terminal number", v.get("vehicleId"))
        return None
    d = db.one(conn, "SELECT * FROM dbo.devices WHERE tenant_id = :t AND vendor_vehicle_id = :v", t=tenant_id,
               v=v["vehicleId"])
    if d is None:
        d = db.one(conn, "SELECT * FROM dbo.devices WHERE tenant_id = :t AND terminal_no = :n AND deleted_at IS NULL "
                         "AND vendor_vehicle_id IS NULL", t=tenant_id, n=tno)
    proto = v.get("protocol") if v.get("protocol") is not None else (d or {}).get("protocol_code")
    if proto is None:
        log.warning("Skipping vendor vehicle %s: no protocol", v.get("vehicleId"))
        return None
    if not db.scalar(conn, "SELECT COUNT(*) FROM dbo.protocols WHERE code = :c", c=proto):
        db.execute(conn, "INSERT INTO dbo.protocols (code, name) VALUES (:c, :n)", c=proto, n=f"P{proto}")
    grp = db.one(conn, "SELECT id FROM dbo.device_groups WHERE tenant_id = :t AND vendor_group_id = :v", t=tenant_id,
                 v=v["groupId"])
    gid = grp["id"] if grp else upsert_group(conn, tenant_id, v["groupId"])["id"]
    now = times.to_db(times.now())
    name = truncate(v["plate"] if v.get("plate") and v["plate"].strip() else tno, 100)
    if d is None:
        did = db.insert_returning_id(conn, "devices", {"tenant_id": tenant_id, "group_id": gid, "terminal_no": tno,
                                                       "name": name, "protocol_code": proto, "camera_count": 0,
                                                       "created_at": now, "updated_at": now})
        d = db.one(conn, "SELECT * FROM dbo.devices WHERE id = :id", id=did)
    d.update(vendor_vehicle_id=v["vehicleId"], group_id=gid, terminal_no=tno, protocol_code=proto)
    if v.get("plate") and v["plate"].strip():
        d["name"] = name
    if v.get("terminalType") is not None:
        d["model_id"] = _model_id(conn, v["terminalType"])
    if v.get("vehicleType") is not None and db.scalar(conn, "SELECT COUNT(*) FROM dbo.object_types WHERE id = :i",
                                                      i=v["vehicleType"]):
        d["object_type_id"] = v["vehicleType"]
    for key, col, n in [("plateColor", "plate_color", 30), ("sim", "sim_number", 30), ("frameNo", "frame_no", 60),
                        ("remark", "remark", 500), ("drivingLicense", "driving_license", 60),
                        ("driverName", "driver_name", 150), ("driverCard", "driver_card", 60),
                        ("driverPhone", "driver_phone", 30), ("driverRemark", "driver_remark", 500)]:
        if v.get(key) is not None:
            d[col] = truncate(str(v[key]), n)
    cn = v.get("cameraNum")
    if cn is not None and 0 <= cn <= 16:
        d["camera_count"] = cn
    if v.get("cameraLine") and CAMERA_LINES.match(v["cameraLine"]):
        d["camera_lines"] = v["cameraLine"]
    if v.get("driverGender") in (0, 1):
        d["driver_gender"] = v["driverGender"]
    for key, col in [("activationTme", "activated_at"), ("expireDate", "expires_at"),
                     ("insuranceDueDate", "insurance_due_at"), ("maintainDate", "maintenance_due_at"),
                     ("createTime", "vendor_created_at"), ("updateTime", "vendor_updated_at")]:
        parsed = vt.parse(v.get(key))
        if parsed is not None:
            d[col] = times.to_db(parsed)
    d.update(deleted_at=None, synced_at=now, updated_at=now)
    cols = [c for c in d if c != "id"]
    db.execute(conn, f"UPDATE dbo.devices SET {', '.join(f'{c} = :{c}' for c in cols)} WHERE id = :id", **d)
    return d


def _search_local(conn, t, group_id, like, page_no, size):
    where = ("(:t = 0 OR tenant_id = :t) AND deleted_at IS NULL AND (:g IS NULL OR group_id = :g) AND "
             "(:k IS NULL OR lower(name) LIKE :k OR terminal_no LIKE :k OR lower(driver_name) LIKE :k)")
    total = db.scalar(conn, f"SELECT COUNT(*) FROM dbo.devices WHERE {where}", t=t, g=group_id, k=like)
    rows = db.rows(conn, f"SELECT * FROM dbo.devices WHERE {where} " +
                   db.page_clause(conn.dialect.name, "name, id", paging.offset(page_no, size), size),
                   t=t, g=group_id, k=like)
    return [device_dto(r) for r in rows], total


@router.get("/devices")
def devices_list(groupId: int | None = None, keyword: str | None = None, pageNumber: int = Query(1, ge=1),
                 pageSize: int = Query(20, ge=1, le=100), me: AuthPrincipal = Depends(require("device.read"))):
    t = me.tenant_id
    group = None
    if groupId is not None:
        with db.read_only() as c:
            group = load_group(c, t, groupId)
    result = (bsj.get_vehicle_list(t, group["vendor_group_id"]) if group and group["vendor_group_id"] is not None
              else bsj.get_child_vehicles(t))
    like = lower_like(keyword)

    def match(d):
        return like is None or any(x and like.strip("%") in x.lower() for x in
                                   (d["name"], d["terminalNo"], d["driver"]["name"]))

    def persist(data):
        with db.transaction() as c:
            saved = [upsert_vehicle(c, t, v) for v in data]
        dtos = [device_dto(d) for d in saved if d]
        dtos = sorted([d for d in dtos if (groupId is None or d["groupId"] == groupId) and match(d)],
                      key=lambda d: (d["name"] or "").lower())
        return paging.slice_list(dtos, pageNumber, pageSize)

    def map_only(data):
        dtos = [_unsaved(v) for v in data if group is None or v.get("groupId") == group["vendor_group_id"]]
        return paging.slice_list([d for d in dtos if match(d)], pageNumber, pageSize)

    def local():
        with db.read_only() as c:
            rows, total = _search_local(c, t, groupId, like, pageNumber, pageSize)
            synced = db.scalar(c, "SELECT MAX(synced_at) FROM dbo.devices WHERE (:t = 0 OR tenant_id = :t) AND "
                                  "deleted_at IS NULL", t=t)
        return Local((rows, total), not rows, times.as_utc(synced) if synced else None)
    s = first.read(result, lambda d: len(d) == 0, persist, map_only, local)
    items, total = s.data
    return envelope.sourced(items, total, s.info)


@router.get("/devices/{did}")
def devices_get(did: int, me: AuthPrincipal = Depends(require("device.read"))):
    t = me.tenant_id
    with db.read_only() as c:
        local = devices_repo.require(c, t, did)
    result = (VendorResult.not_linked() if local["vendor_vehicle_id"] is None
              else bsj.get_vehicle(t, local["vendor_vehicle_id"]))

    def persist(v):
        with db.transaction() as c:
            stored = upsert_vehicle(c, t, v)
        return device_dto(stored or local)
    s = first.read(result, lambda v: v.get("vehicleId") is None, persist, _unsaved,
                   lambda: Local(device_dto(local), False, times.as_utc(local.get("synced_at"))))
    return envelope.sourced(s.data, s.total, s.info)


class DeviceRequest(BaseModel):
    groupId: int
    name: str = Field(min_length=1, max_length=100)
    terminalNo: str = Field(pattern=r"^[0-9A-Za-z]{11,20}$")
    modelName: str = Field(min_length=1, max_length=60)
    protocol: int = Field(ge=1, le=3)
    objectTypeId: int
    cameraCount: int = Field(ge=0, le=16)
    plateColor: str | None = Field(None, max_length=30)
    simNumber: str | None = Field(None, max_length=30)
    serviceCode: str | None = Field(None, max_length=20)
    remark: str | None = Field(None, max_length=500)
    frameNo: str | None = Field(None, max_length=60)
    insuranceDueAt: dt.datetime | None = None
    maintenanceDueAt: dt.datetime | None = None
    driverName: str | None = Field(None, max_length=150)
    driverCard: str | None = Field(None, max_length=60)
    driverPhone: str | None = Field(None, max_length=30)
    driverGender: int | None = Field(None, ge=0, le=1)
    drivingLicense: str | None = Field(None, max_length=60)
    driverRemark: str | None = Field(None, max_length=500)
    confirmChargeableChange: bool | None = None
    vehicleId: int | None = None
    unlinkVehicle: bool | None = None


def _validate(conn, r: DeviceRequest) -> int:
    expected = 11 if r.protocol == 1 else 15
    if len(r.terminalNo) != expected:
        raise ApiException(ErrorCode.INVALID_VALUE, f"terminalNo must have {expected} characters for protocol {r.protocol}")
    model = db.one(conn, "SELECT id FROM dbo.device_models WHERE name = :n", n=r.modelName)
    if not model:
        raise ApiException(ErrorCode.INVALID_REFERENCE, "Unknown device model")
    protos = [x["protocol_code"] for x in db.rows(conn, "SELECT protocol_code FROM dbo.device_model_protocols "
                                                        "WHERE model_id = :m", m=model["id"])]
    if protos and r.protocol not in protos:
        raise ApiException(ErrorCode.INVALID_VALUE, "The device model does not support this protocol")
    if not db.scalar(conn, "SELECT COUNT(*) FROM dbo.object_types WHERE id = :i", i=r.objectTypeId):
        raise ApiException(ErrorCode.INVALID_REFERENCE, "Unknown object type")
    return model["id"]


def _vehicle_link(conn, device_tenant: int, device_id, current, r: DeviceRequest):
    if r.unlinkVehicle:
        if r.vehicleId is not None:
            raise ApiException(ErrorCode.INVALID_VALUE, "Send either vehicleId or unlinkVehicle=true, not both")
        return None
    if r.vehicleId is None or r.vehicleId == current:
        return current
    v = db.one(conn, "SELECT id, vehicle_number, status FROM dbo.vehicles WHERE tenant_id = :t AND id = :i AND "
                     "deleted_at IS NULL", t=device_tenant, i=r.vehicleId)
    if not v:
        raise ApiException(ErrorCode.INVALID_REFERENCE, "Unknown vehicleId")
    if v["status"] != "ACTIVE":
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "Only active vehicles can be fitted with a device")
    other = db.one(conn, "SELECT id, name, terminal_no FROM dbo.devices WHERE tenant_id = :t AND vehicle_id = :v AND "
                         "deleted_at IS NULL", t=device_tenant, v=r.vehicleId)
    if other and other["id"] != device_id:
        raise ApiException(ErrorCode.RESOURCE_IN_USE, f"Vehicle {v['vehicle_number']} already has device "
                                                      f"{other['name']} ({other['terminal_no']})")
    return r.vehicleId


def _write_body(vehicle_id, vendor_group_id, r: DeviceRequest) -> dict:
    vt = _vt()
    body = {"vehicleId": vehicle_id, "groupId": vendor_group_id, "plate": r.name.strip(), "plateColor": r.plateColor,
            "vehicleType": r.objectTypeId, "sim": r.simNumber, "terminalNo": r.terminalNo, "terminalType": r.modelName,
            "cameraNum": r.cameraCount, "protocol": r.protocol, "serviceCode": r.serviceCode, "remark": r.remark,
            "drivingLicense": r.drivingLicense, "insuranceDueDate": vt.format(r.insuranceDueAt),
            "maintainDate": vt.format(r.maintenanceDueAt), "driverName": r.driverName, "driverCard": r.driverCard,
            "driverPhone": r.driverPhone, "driverGender": r.driverGender, "driverRemark": r.driverRemark,
            "frameNo": r.frameNo}
    return {k: v for k, v in body.items() if v is not None}


def _sanitized(r: DeviceRequest) -> dict:
    return {"groupId": r.groupId, "name": r.name, "terminalNo": r.terminalNo, "modelName": r.modelName,
            "protocol": r.protocol, "objectTypeId": r.objectTypeId, "vehicleId": r.vehicleId,
            "unlinkVehicle": r.unlinkVehicle}


@router.post("/devices")
def devices_create(body: DeviceRequest, me: AuthPrincipal = Depends(require("device.create"))):
    t = me.tenant_id
    with db.read_only() as c:
        group = load_group(c, t, body.groupId)
        vgid = require_linked(group["vendor_group_id"])
        _validate(c, body)
        if db.scalar(c, "SELECT COUNT(*) FROM dbo.devices WHERE (:t = 0 OR tenant_id = :t) AND terminal_no = :n AND "
                        "deleted_at IS NULL", t=t, n=body.terminalNo):
            raise ApiException(ErrorCode.TERMINAL_NO_TAKEN)
        device_tenant = group["tenant_id"]
        vehicle_id = _vehicle_link(c, device_tenant, None, None, body)   # fail before the vendor write
    created = require_write_success(bsj.add_vehicle(t, _write_body(None, vgid, body)))
    with db.transaction() as c:
        if not isinstance(created, dict) or created.get("vehicleId") is None:
            audit.record(c, t, me.user_id, "DEVICE_CREATE", "DEVICE", None, None, _sanitized(body))
            return envelope.accepted(None, {"syncPending": True})
        d = upsert_vehicle(c, t, created)
        if d is None:
            return envelope.accepted(None, {"syncPending": True})
        if vehicle_id is not None and not db.one(c, "SELECT id FROM dbo.devices WHERE tenant_id = :t AND vehicle_id = :v "
                                                    "AND deleted_at IS NULL AND id <> :i", t=device_tenant, v=vehicle_id,
                                                    i=d["id"]):
            db.execute(c, "UPDATE dbo.devices SET vehicle_id = :v WHERE id = :i", v=vehicle_id, i=d["id"])
            d["vehicle_id"] = vehicle_id
        audit.record(c, t, me.user_id, "DEVICE_CREATE", "DEVICE", d["id"], None, _sanitized(body))
        return envelope.created(device_dto(d))


@router.put("/devices/{did}")
def devices_update(did: int, body: DeviceRequest, me: AuthPrincipal = Depends(require("device.update"))):
    t = me.tenant_id
    with db.read_only() as c:
        local = devices_repo.require(c, t, did)
        vid = require_linked(local["vendor_vehicle_id"])
        group = load_group(c, t, body.groupId)
        vgid = require_linked(group["vendor_group_id"])
        model_id = _validate(c, body)
        if db.scalar(c, "SELECT COUNT(*) FROM dbo.devices WHERE (:t = 0 OR tenant_id = :t) AND terminal_no = :n AND "
                        "deleted_at IS NULL AND id <> :i", t=t, n=body.terminalNo, i=did):
            raise ApiException(ErrorCode.TERMINAL_NO_TAKEN)
        if local.get("model_id") != model_id and not body.confirmChargeableChange:
            raise ApiException(ErrorCode.CHARGEABLE_CHANGE)
        _vehicle_link(c, local["tenant_id"], did, local.get("vehicle_id"), body)
    require_write_success(bsj.update_vehicle(t, _write_body(vid, vgid, body)))
    with db.transaction() as c:
        d = devices_repo.require(c, t, did)
        before = {"name": d["name"], "terminalNo": d["terminal_no"], "groupId": d["group_id"],
                  "vehicleId": d.get("vehicle_id")}
        vt = _vt()
        db.execute(c, """UPDATE dbo.devices SET vehicle_id=:vehicle_id, group_id=:gid, name=:name, terminal_no=:tno,
            model_id=:mid, protocol_code=:proto, object_type_id=:ot, camera_count=:cc, plate_color=:pc, sim_number=:sim,
            remark=:remark, frame_no=:fno, insurance_due_at=:ins, maintenance_due_at=:mnt, driver_name=:dn,
            driver_card=:dc, driver_phone=:dp, driver_gender=:dg, driving_license=:dl, driver_remark=:dr,
            synced_at=:now, updated_at=:now WHERE id=:id""",
                   vehicle_id=_vehicle_link(c, d["tenant_id"], did, d.get("vehicle_id"), body), gid=group["id"],
                   name=body.name.strip(), tno=body.terminalNo, mid=model_id, proto=body.protocol, ot=body.objectTypeId,
                   cc=body.cameraCount, pc=body.plateColor, sim=body.simNumber, remark=body.remark, fno=body.frameNo,
                   ins=times.to_db(times.millis(body.insuranceDueAt)) if body.insuranceDueAt else None,
                   mnt=times.to_db(times.millis(body.maintenanceDueAt)) if body.maintenanceDueAt else None,
                   dn=body.driverName, dc=body.driverCard, dp=body.driverPhone, dg=body.driverGender,
                   dl=body.drivingLicense, dr=body.driverRemark, now=times.to_db(times.now()), id=did)
        audit.record(c, t, me.user_id, "DEVICE_UPDATE", "DEVICE", did, before, _sanitized(body))
        return envelope.ok(device_dto(devices_repo.require(c, t, did)))


@router.delete("/devices/{did}")
def devices_delete(did: int, me: AuthPrincipal = Depends(require("device.delete"))):
    t = me.tenant_id
    with db.read_only() as c:
        local = devices_repo.require(c, t, did)
    vid = require_linked(local["vendor_vehicle_id"])
    require_write_success(bsj.delete_vehicles(t, vid))
    with db.transaction() as c:
        db.execute(c, "UPDATE dbo.devices SET deleted_at = :now WHERE id = :id", now=times.to_db(times.now()), id=did)
        audit.record(c, t, me.user_id, "DEVICE_DELETE", "DEVICE", did,
                     {"terminalNo": local["terminal_no"], "vendorVehicleId": vid}, None)
    return envelope.ok(None)


class TransferRequest(BaseModel):
    deviceIds: list[int] = Field(min_length=1, max_length=1000)
    groupId: int
    fromVendorUserId: int | None = None
    toVendorUserId: int | None = None


@router.post("/devices/transfer")
def devices_transfer(body: TransferRequest, me: AuthPrincipal = Depends(require("device.update"))):
    t = me.tenant_id
    with db.read_only() as c:
        group = load_group(c, t, body.groupId)
        vgid = require_linked(group["vendor_group_id"])
        moving = devices_repo.find_active_by_ids(c, t, set(body.deviceIds))
        if len(moving) != len(set(body.deviceIds)):
            raise ApiException.not_found("Device")
        vids = [require_linked(d["vendor_vehicle_id"]) for d in moving]
        old_u = vendor_users.vendor_user_id(c, t, body.fromVendorUserId)
        new_u = vendor_users.vendor_user_id(c, t, body.toVendorUserId)
    require_write_success(bsj.transfer_vehicle(t, {"vehicleIds": vids, "groupId": vgid, "oldUserId": old_u,
                                                   "newUserId": new_u}))
    out = []
    with db.transaction() as c:
        for d in devices_repo.find_active_by_ids(c, t, body.deviceIds):
            before = d["group_id"]
            now = times.to_db(times.now())
            db.execute(c, "UPDATE dbo.devices SET group_id = :g, synced_at = :now, updated_at = :now WHERE id = :id",
                       g=group["id"], now=now, id=d["id"])
            d["group_id"] = group["id"]
            out.append(device_dto(d))
            audit.record(c, t, me.user_id, "DEVICE_TRANSFER", "DEVICE", d["id"], {"groupId": before},
                         {"groupId": group["id"], "oldVendorUserId": old_u, "newVendorUserId": new_u})
    return envelope.listing(out)


# =============================================================================================== asset tree
def _node(group: dict, devices: list[dict]) -> dict:
    now = times.now()
    srt = sorted(devices, key=lambda d: (d["name"] is None, (d["name"] or "").lower()))
    expired = sum(1 for d in srt if d["expiresAt"] and times.as_utc(d["expiresAt"]) < now)
    return {"group": group, "deviceCount": len(srt), "expiredCount": expired, "devices": srt}


def _tree(nodes: list[dict]) -> dict:
    by_model: dict[str, int] = {}
    for n in nodes:
        for d in n["devices"]:
            k = "UNKNOWN" if d["modelId"] is None else str(d["modelId"])
            by_model[k] = by_model.get(k, 0) + 1
    srt = sorted(nodes, key=lambda n: (n["group"]["name"] is None, (n["group"]["name"] or "").lower()))
    return {"groupCount": len(srt), "deviceCount": sum(n["deviceCount"] for n in srt),
            "expiredCount": sum(n["expiredCount"] for n in srt), "byModelId": by_model, "groups": srt}


@router.get("/assets/tree")
def asset_tree(vendorUserId: int | None = None, me: AuthPrincipal = Depends(require("device.read"))):
    t = me.tenant_id
    uid = None
    if vendorUserId is not None:
        with db.read_only() as c:
            uid = vendor_users.vendor_user_id(c, t, vendorUserId)
    result = bsj.get_user_devices(t, uid)

    def persist(data):
        nodes = []
        with db.transaction() as c:
            for g in data:
                if g.get("groupId") is None:
                    continue
                grp = upsert_group(c, t, g["groupId"], g.get("groupName"), g.get("email"), g.get("phone"))
                saved = [upsert_vehicle(c, t, v) for v in (g.get("vehicleList") or [])]
                nodes.append(_node(group_dto(grp), [device_dto(d) for d in saved if d]))
        return _tree(nodes)

    def map_only(data):
        return _tree([_node(_vendor_group_dto(g), [_unsaved(v) for v in (g.get("vehicleList") or [])])
                      for g in data if g.get("groupId") is not None])

    def local():
        if vendorUserId is not None:
            return Local(_tree([]), True, None)
        with db.read_only() as c:
            by_group: dict = {}
            for d in devices_repo.find_all_active(c, t):
                by_group.setdefault(d["group_id"], []).append(device_dto(d))
            nodes = [_node(group_dto(g), by_group.get(g["id"], [])) for g in _active_groups(c, t)]
            synced = db.scalar(c, "SELECT MAX(synced_at) FROM dbo.devices WHERE (:t = 0 OR tenant_id = :t) AND "
                                  "deleted_at IS NULL", t=t)
        return Local(_tree(nodes), not nodes, times.as_utc(synced) if synced else None)
    s = first.read(result, lambda d: len(d) == 0, persist, map_only, local)
    return envelope.sourced(s.data, s.total, s.info)


# =============================================================================================== renewals
class RenewalRequest(BaseModel):
    deviceIds: list[int] = Field(min_length=1, max_length=1000)
    years: int = Field(ge=1, le=10)
    confirm: bool = False


@router.post("/renewals")
def renewals_create(body: RenewalRequest, me: AuthPrincipal = Depends(require("renewal.manage"))):
    t = me.tenant_id
    if not body.confirm:
        raise ApiException(ErrorCode.CONFIRMATION_REQUIRED, "Renewal consumes vendor coins; repeat with confirm=true")
    with db.read_only() as c:
        terminals = [d["terminal_no"] for d in devices_repo.resolve(c, t, body.deviceIds, 1000)]
    r = require_write_success(bsj.recharge(t, {"year": body.years, "queryParams": terminals, "queryType": 1}))
    coins = None if not isinstance(r, dict) else (r.get("Coins", r.get("coins")))
    success = None if not isinstance(r, dict) else r.get("successCount")
    with db.transaction() as c:
        rid = db.insert_returning_id(c, "device_renewals", {
            "tenant_id": t, "requested_by": me.user_id, "years": body.years, "terminal_nos": json.dumps(terminals),
            "coins_consumed": coins, "success_count": success, "created_at": times.to_db(times.now())})
        audit.record(c, t, me.user_id, "DEVICE_RENEWAL", "DEVICE_RENEWAL", rid, None,
                     {"deviceIds": body.deviceIds, "years": body.years})
    return envelope.created({"id": rid, "requestedBy": me.user_id, "years": body.years, "terminalNos": terminals,
                             "coinsConsumed": coins, "successCount": success, "createdAt": times.now()})


@router.get("/renewals")
def renewals_list(pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
                  me: AuthPrincipal = Depends(require("renewal.manage"))):
    t = me.tenant_id
    with db.read_only() as c:
        total = db.scalar(c, "SELECT COUNT(*) FROM dbo.device_renewals WHERE (:t = 0 OR tenant_id = :t)", t=t)
        rows = db.rows(c, "SELECT id, requested_by, years, terminal_nos, coins_consumed, success_count, created_at FROM "
                          "dbo.device_renewals WHERE (:t = 0 OR tenant_id = :t) " +
                       db.page_clause(c.dialect.name, "created_at DESC, id DESC", paging.offset(pageNumber, pageSize),
                                      pageSize), t=t)
    return envelope.page([{"id": r["id"], "requestedBy": r["requested_by"], "years": r["years"],
                           "terminalNos": jlist(r["terminal_nos"]), "coinsConsumed": r["coins_consumed"],
                           "successCount": r["success_count"], "createdAt": r["created_at"]} for r in rows], total)
