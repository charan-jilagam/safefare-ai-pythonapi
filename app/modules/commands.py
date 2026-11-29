"""Vendor instructions (/api/v1/commands): validation per type, send, result refresh, 8.1 properties, 8.30 pass-through."""
from __future__ import annotations

import datetime as dt
import json
import re

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import db
from ..common import audit, envelope, paging, times
from ..common.errors import ApiException, ErrorCode
from ..common.util import in_clause
from ..config import get_settings
from ..security.deps import require
from ..security.principal import AuthPrincipal
from ..vendor import first
from ..vendor.api import bsj
from ..vendor.client import get_client
from ..vendor.errors import require_write_success
from ..vendor.first import Local
from ..vendor.status import VendorResult
from ..vendor.times import VendorTimes

router = APIRouter(prefix="/api/v1", tags=["commands"])
MAX_TARGETS = 1000
RESULT_TIMEOUT = dt.timedelta(minutes=30)
OPEN = ("QUEUED", "SENT")


class CT:
    def __init__(self, section, path, post=False, critical=False, single=False, required=(), optional=(), formats=None):
        self.section, self.path, self.post, self.critical, self.single = section, path, post, critical, single
        self.required, self.optional = list(required), list(optional)
        self.formats = {k: re.compile(v) for k, v in (formats or {}).items()}

    def definition(self, name: str) -> dict:
        return {"type": name, "section": self.section, "vendorPath": self.path, "method": "POST" if self.post else "GET",
                "critical": self.critical, "singleDevice": self.single, "required": self.required,
                "optional": self.optional, "formats": {k: v.pattern for k, v in self.formats.items()}}


TYPES: dict[str, CT] = {
    "PROPERTIES_QUERY": CT("8.1", "/command/propertiesQuery", single=True),
    "WAKE_UP": CT("8.3", "/command/wakenDevice"),
    "TEXT_MESSAGE": CT("8.5", "/command/textDownload", required=["text"], formats={"text": r"^.{1,200}$"}),
    "ADAS_PARAMS": CT("8.6", "/command/adasParamSet", post=True, required=["adasParam"]),
    "DMS_PARAMS": CT("8.7", "/command/dmsParamSet", post=True, required=["dmsParam"]),
    "MILEAGE_RESET": CT("8.8", "/command/vehicleOdometerReadSet", critical=True, required=["text"],
                        formats={"text": r"^\d{1,9}(\.\d{1,3})?$"}),
    "OIL_ELECTRIC": CT("8.9", "/command/oilElectricSet", critical=True, required=["oilSetType"],
                       formats={"oilSetType": r"^[123]$"}),
    "OVERSPEED": CT("8.10", "/command/travelParamSet", required=["text"], formats={"text": r"^\d{1,3},\d{1,5}$"}),
    "REPORT_INTERVAL": CT("8.11", "/command/backParamSet", required=["text"], formats={"text": r"^\d{1,6},\d{1,6}$"}),
    "INSTANT_PHOTO": CT("8.12", "/command/instantShot", required=["text"], formats={"text": r"^([0-9]|1[0-6]),[1-8]$"}),
    "TIMED_PHOTO": CT("8.13", "/command/timingPhotoSet", post=True, required=["timingPhoto"]),
    "CUSTOM_VOICE": CT("8.14", "/command/customVoiceDownLoad", post=True, required=["voiceParam"]),
    "BSD_PARAMS": CT("8.15", "/command/bsdParamSet", required=["text"], formats={"text": r"^([1-9]|10),([1-9]|10)$"}),
    "TIMEZONE": CT("8.16", "/command/timezoneSet", required=["text"], formats={"text": r"^-?\d{1,2}:\d{2}$"}),
    "WORK_MODE": CT("8.17", "/command/workModeCodeSet", required=["workType"],
                    optional=["timeInterval", "clockTime", "smartModeParam"],
                    formats={"workType": r"^([1-9]|1[0-2])$", "clockTime": r"^\d{2}:\d{2}:\d{2}$"}),
    "OUTPUT_CONTROL": CT("8.18", "/command/outputControlSet", post=True, critical=True, required=["outputControlSet"],
                         optional=["oilSetType"]),
    "BLUETOOTH": CT("8.19", "/command/bluetoothSet", post=True, required=["bluetoothSet"]),
    "FUEL_CALIBRATION": CT("8.20", "/command/fuelSet", post=True, required=["scales"]),
    "TEMPERATURE_THRESHOLD": CT("8.21", "/command/temperatureSet", post=True, required=["temperatureParam"], optional=["name"]),
    "LOAD_CALIBRATION": CT("8.22", "/command/loadSet", post=True, required=["loadInfoList"]),
    "AIN_CALIBRATION": CT("8.23", "/command/ainSet", post=True, required=["sensorReq"]),
    "LISTEN_IN": CT("8.24", "/command/phoneMonitor", critical=True, required=["text"], formats={"text": r"^\+?[0-9]{3,20}$"}),
    "LOCATION_INTERVAL": CT("8.25", "/command/locationIntervalSet", required=["timeInterval"],
                            formats={"timeInterval": r"^\d{1,6}$"}),
    "LOCATION_NOW": CT("8.26", "/command/locationInfoGet"),
    "SOS_CALL": CT("8.27", "/command/requestCallSos"),
    "REMOTE_OPERATE": CT("8.28", "/command/remoteOperateTerminal", post=True, critical=True, required=["operateTerminal"]),
    "PASSTHROUGH": CT("8.29", "/command/passThroughSet", critical=True, required=["passThroughType", "content"],
                      formats={"passThroughType": r"^\d{1,5}$", "content": r"^[0-9A-Fa-f]{2,2000}$"}),
}


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


def validate(ct: CT, name: str, params: dict | None) -> dict:
    p = params or {}
    for key in p:
        if key not in ct.required and key not in ct.optional:
            raise ApiException(ErrorCode.INVALID_VALUE, f"Unsupported parameter for {name}: {key}")
    for key in ct.required:
        v = p.get(key)
        if v is None or (isinstance(v, str) and not v.strip()):
            raise ApiException(ErrorCode.INVALID_VALUE, f"params.{key} is required for {name}")
    clean: dict = {}
    for key, v in p.items():
        if v is None:
            continue
        scalar = isinstance(v, (str, int, float, bool))
        if not ct.post and not scalar:
            raise ApiException(ErrorCode.INVALID_VALUE, f"params.{key} must be a single value")
        fmt = ct.formats.get(key)
        if fmt and (not scalar or not fmt.match(str(v).lower() if isinstance(v, bool) else str(v))):
            raise ApiException(ErrorCode.INVALID_VALUE, f"params.{key} must match {fmt.pattern}")
        clean[key] = v
    return clean


def _text(v):
    return None if v is None or str(v).strip() == "" else str(v)


def outcomes(name: str, devices: list[dict], data) -> dict[str, dict]:
    """terminalNo -> {accepted, commandNo, failReason} from the vendor's send answer."""
    res: dict[str, dict] = {}
    if not data:
        return {d["terminal_no"]: {"accepted": True, "commandNo": None, "failReason": None} for d in devices}
    if name == "PROPERTIES_QUERY" or (isinstance(data, dict) and "commandNo" in data and "successList" not in data):
        no = _text(data.get("commandNo")) if isinstance(data, dict) else None
        return {d["terminal_no"]: {"accepted": True, "commandNo": no, "failReason": None} for d in devices}
    for n in (data.get("successList") or []) if isinstance(data, dict) else []:
        term = n if isinstance(n, str) else _text(n.get("terminalNo"))
        if term:
            res[term] = {"accepted": True, "commandNo": None if isinstance(n, str) else _text(n.get("commandNo")),
                         "failReason": None}
    for n in (data.get("failList") or []) if isinstance(data, dict) else []:
        term = n if isinstance(n, str) else _text(n.get("terminalNo"))
        if term:
            res[term] = {"accepted": False, "commandNo": None,
                         "failReason": _text(n.get("failMsg")) if isinstance(n, dict) else "Rejected by the vendor"}
    for d in devices:
        res.setdefault(d["terminal_no"], {"accepted": False, "commandNo": None, "failReason": "Not reported by the vendor"})
    return res


def _parse(v):
    if v is None:
        return None
    try:
        return json.loads(v)
    except ValueError:
        return v


def _targets(conn, tenant_id: int, cid: int) -> list[dict]:
    return db.rows(conn, "SELECT id, command_id, device_id, terminal_no, vendor_command_no, status, fail_reason, result, "
                         "vendor_cmd_type, vendor_result, poll_attempts, sent_at, finished_at FROM dbo.command_targets "
                         "WHERE (:t = 0 OR tenant_id = :t) AND command_id = :c ORDER BY id", t=tenant_id, c=cid)


def _command(conn, tenant_id: int, cid: int) -> dict:
    r = db.one(conn, "SELECT id, tenant_id, requested_by, command_type, vendor_endpoint, payload, target_count, status, "
                     "created_at, completed_at FROM dbo.commands WHERE (:t = 0 OR tenant_id = :t) AND id = :i", t=tenant_id, i=cid)
    if not r:
        raise ApiException.not_found("Command")
    return r


def _dto(c: dict, targets: list[dict]) -> dict:
    ct = TYPES.get(c["command_type"])
    return {"id": c["id"], "type": c["command_type"], "section": ct.section if ct else None, "status": c["status"],
            "targetCount": c["target_count"], "requestedBy": c["requested_by"], "params": _parse(c["payload"]),
            "createdAt": _f(c["created_at"]), "completedAt": _f(c["completed_at"]),
            "targets": [{"id": t["id"], "deviceId": t["device_id"], "terminalNo": t["terminal_no"], "status": t["status"],
                         "vendorCommandNo": t["vendor_command_no"], "failReason": t["fail_reason"],
                         "vendorResult": t["vendor_result"], "vendorCmdType": t["vendor_cmd_type"],
                         "result": _parse(t["result"]), "sentAt": _f(t["sent_at"]), "finishedAt": _f(t["finished_at"])}
                        for t in targets]}


def _load(conn, tenant_id, cid) -> dict:
    return _dto(_command(conn, tenant_id, cid), _targets(conn, tenant_id, cid))


class CommandRequest(BaseModel):
    type: str
    deviceIds: list[int] = Field(min_length=1)
    params: dict | None = None
    confirm: bool = False


@router.get("/commands/types")
def types(me: AuthPrincipal = Depends(require("command.send"))):
    return envelope.listing([ct.definition(n) for n, ct in TYPES.items()])


@router.post("/commands")
def send(body: CommandRequest, me: AuthPrincipal = Depends(require("command.send"))):
    t = me.require_tenant()
    ct = TYPES.get(body.type)
    if ct is None:
        raise ApiException(ErrorCode.VALIDATION_FAILED, f"Unknown command type: {body.type}")
    if ct.critical:
        if not me.has("command.critical"):
            raise ApiException(ErrorCode.FORBIDDEN, "This instruction requires the command.critical permission")
        if not body.confirm:
            raise ApiException(ErrorCode.CONFIRMATION_REQUIRED)
    params = validate(ct, body.type, body.params)
    ids = list(dict.fromkeys(body.deviceIds))
    limit = 1 if ct.single else MAX_TARGETS
    if len(ids) > limit:
        raise ApiException(ErrorCode.INVALID_VALUE, f"At most {limit} devices per request")
    with db.read_only() as c:
        frag, p = in_clause("d", ids)
        devices = db.rows(c, f"SELECT id, tenant_id, name, terminal_no, vendor_vehicle_id FROM dbo.devices "
                             f"WHERE tenant_id = :t AND deleted_at IS NULL AND id IN ({frag})", t=t, **p)
    if len(devices) != len(ids):
        raise ApiException.not_found("Device")
    if any(d["vendor_vehicle_id"] is None for d in devices):
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED,
                           "Some devices are not linked to the vendor (not synced); no instruction was sent")
    cl = get_client()
    if body.type == "PROPERTIES_QUERY":
        result = cl.get(t, ct.path, {"vehicleId": devices[0]["vendor_vehicle_id"]})
    else:
        terminals = ",".join(d["terminal_no"] for d in devices)
        if ct.post:
            result = cl.post(t, ct.path, {**params, "terminalNo": terminals})
        else:
            result = cl.get(t, ct.path, {**params, "terminalNo": terminals})
    data = require_write_success(result)
    out = outcomes(body.type, devices, data)
    with db.transaction() as c:
        now = times.to_db(times.now())
        accepted = sum(1 for o in out.values() if o["accepted"])
        status = "FAILED" if accepted == 0 else "PARTIAL" if accepted < len(devices) else "SENT"
        cid = db.insert_returning_id(c, "commands", {
            "tenant_id": t, "requested_by": me.user_id, "command_type": body.type, "vendor_endpoint": ct.path,
            "payload": json.dumps(params), "target_count": len(devices), "status": status,
            "completed_at": now if accepted == 0 else None, "created_at": now})
        for d in devices:
            o = out[d["terminal_no"]]
            db.execute(c, "INSERT INTO dbo.command_targets (tenant_id, command_id, device_id, terminal_no, vendor_command_no, "
                          "status, fail_reason, sent_at, finished_at, poll_attempts) VALUES (:t, :c, :d, :tn, :no, :st, :fr, "
                          ":sent, :fin, 0)", t=t, c=cid, d=d["id"], tn=d["terminal_no"], no=o["commandNo"],
                       st="SENT" if o["accepted"] else "FAILED", fr=(o["failReason"] or None) and o["failReason"][:200],
                       sent=now, fin=None if o["accepted"] else now)
        audit.record(c, t, me.user_id, "COMMAND_SEND", "COMMAND", cid, None,
                     {"type": body.type, "deviceIds": body.deviceIds, "params": params})
        return envelope.created(_load(c, t, cid))


@router.get("/commands")
def list_commands(type: str | None = None, deviceId: int | None = None, pageNumber: int = Query(1, ge=1),
                  pageSize: int = Query(20, ge=1, le=100), me: AuthPrincipal = Depends(require("command.send"))):
    if type is not None and type not in TYPES:
        raise ApiException(ErrorCode.VALIDATION_FAILED, f"Unknown command type: {type}")
    where = (" WHERE (:t = 0 OR tenant_id = :t) AND (:ty IS NULL OR command_type = :ty) AND (:d IS NULL OR id IN "
             "(SELECT command_id FROM dbo.command_targets WHERE (:t = 0 OR tenant_id = :t) AND device_id = :d))")
    p = {"t": me.tenant_id, "ty": type, "d": deviceId}
    with db.read_only() as c:
        total = int(db.scalar(c, "SELECT COUNT(*) FROM dbo.commands" + where, **p) or 0)
        rows = db.rows(c, "SELECT id, tenant_id, requested_by, command_type, vendor_endpoint, payload, target_count, status, "
                          "created_at, completed_at FROM dbo.commands" + where + " "
                       + db.page_clause(c.dialect.name, "created_at DESC, id DESC", paging.offset(pageNumber, pageSize),
                                        pageSize), **p)
    return envelope.page([_dto(r, []) for r in rows], total)


def _apply_results(conn, tenant_id: int, command: dict, open_targets: list[dict], results: list[dict]):
    by_no = {r.get("commandNo"): r for r in results if r.get("commandNo")}
    now = times.now()
    for t in open_targets:
        r = by_no.get(t["vendor_command_no"])
        if r is None:
            sent = times.as_utc(t["sent_at"])
            if sent is not None and sent + RESULT_TIMEOUT < now:
                db.execute(conn, "UPDATE dbo.command_targets SET status = 'TIMEOUT', fail_reason = COALESCE(:fr, fail_reason), "
                                 "finished_at = :n, poll_attempts = poll_attempts + 1 WHERE id = :i",
                           fr="No result from the vendor", n=times.to_db(now), i=t["id"])
            continue
        vr = (r.get("result") or "").strip().upper() or None
        status = "SUCCESS" if vr == "SUCCESS" else "FAILED" if vr == "FAIL" else "SENT"
        resp = r.get("resultResponse")
        db.execute(conn, "UPDATE dbo.command_targets SET status = :st, vendor_result = :vr, "
                         "vendor_cmd_type = COALESCE(:ct, vendor_cmd_type), result = COALESCE(:res, result), "
                         "fail_reason = COALESCE(:fr, fail_reason), finished_at = :fin, poll_attempts = poll_attempts + 1 "
                         "WHERE id = :i", st=status, vr=vr[:20] if vr else None, ct=r.get("cmdType"),
                   res=None if resp is None else json.dumps(resp), fr=(r.get("failResult") or None) and str(r["failResult"])[:200],
                   fin=None if status == "SENT" else times.to_db(now), i=t["id"])
        if command["command_type"] == "PROPERTIES_QUERY" and status == "SUCCESS" and isinstance(resp, dict):
            db.execute(conn, "UPDATE dbo.devices SET iccid = COALESCE(:ic, iccid), terminal_model = COALESCE(:m, terminal_model), "
                             "hardware_version = COALESCE(:h, hardware_version), firmware_version = COALESCE(:f, firmware_version), "
                             "terminal_properties = :j, properties_synced_at = :n WHERE tenant_id = :t AND id = :d",
                       ic=(_text(resp.get("iccid")) or "")[:30] or None, m=(_text(resp.get("terminalModel")) or "")[:60] or None,
                       h=(_text(resp.get("hardwareVersion")) or "")[:60] or None,
                       f=(_text(resp.get("firmwareVersion")) or "")[:200] or None, j=json.dumps(resp),
                       n=times.to_db(now), t=tenant_id, d=t["device_id"])
    allt = _targets(conn, tenant_id, command["id"])
    any_open = any(t["status"] in OPEN for t in allt)
    ok = sum(1 for t in allt if t["status"] == "SUCCESS")
    status = (("PARTIAL" if any(t["status"] == "FAILED" for t in allt) else "SENT") if any_open
              else "SUCCESS" if ok == len(allt) else "FAILED" if ok == 0 else "PARTIAL")
    db.execute(conn, "UPDATE dbo.commands SET status = :s, completed_at = :c WHERE id = :i", s=status,
               c=None if any_open else times.to_db(now), i=command["id"])


@router.get("/commands/{cid}")
def get_command(cid: int, refresh: bool = True, me: AuthPrincipal = Depends(require("command.send"))):
    with db.read_only() as c:
        command = _command(c, me.tenant_id, cid)
        tid = command["tenant_id"]
        open_t = [t for t in _targets(c, tid, cid) if t["status"] in OPEN and t["vendor_command_no"]]
    if not refresh or not open_t:
        with db.read_only() as c:
            return envelope.sourced(_load(c, tid, cid), None, first.DataSourceInfo.local(None, None))
    if len(open_t) == 1:
        one = bsj.command_result(tid, open_t[0]["vendor_command_no"])
        result = (VendorResult.success([one.data] if one.data else []) if one.is_success else one)
    else:
        result = bsj.batch_command_result(tid, [t["vendor_command_no"] for t in open_t])

    def persist(lst):
        with db.transaction() as c:
            _apply_results(c, tid, command, open_t, lst)
            return _load(c, tid, cid)

    def local():
        with db.read_only() as c:
            return Local(_load(c, tid, cid), False, None)

    def map_only(lst):
        with db.read_only() as c:
            return _load(c, tid, cid)
    s = first.read(result, lambda lst: False, persist, map_only, local)
    return envelope.sourced(s.data, s.total, s.info)


@router.get("/devices/{dev}/passthrough-data")
def passthrough(dev: int, type: int, frm: dt.datetime = Query(..., alias="from"), to: dt.datetime = Query(...),
                me: AuthPrincipal = Depends(require("device.read"))):
    frm, to = times.as_utc(frm), times.as_utc(to)
    if not frm < to:
        raise ApiException(ErrorCode.INVALID_VALUE, "from must be before to")
    with db.read_only() as c:
        d = db.one(c, "SELECT id, tenant_id, terminal_no, vendor_vehicle_id FROM dbo.devices WHERE (:t = 0 OR tenant_id = :t) "
                      "AND id = :i AND deleted_at IS NULL", t=me.tenant_id, i=dev)
    if not d:
        raise ApiException.not_found("Device")
    t = d["tenant_id"]
    vt = VendorTimes(get_settings().vendor_time_zone)
    query = {"terminalNo": d["terminal_no"], "passThroughType": type, "startTime": vt.format(frm), "endTime": vt.format(to)}
    result = (VendorResult.not_linked() if d["vendor_vehicle_id"] is None
              else get_client().get(t, "/command/queryPassThroughData", query))

    def digits(v):
        s = None if v is None else str(v).strip()
        return int(s) if s and s.isdigit() and len(s) <= 9 else None

    def dto(r):
        return {"id": r.get("id"), "deviceId": dev, "vendorMessageId": r.get("vendorMessageId"),
                "messageType": r.get("messageType"), "content": r.get("content"),
                "createdAt": _f(r.get("createdAt")), "updatedAt": _f(r.get("updatedAt"))}

    def stored():
        with db.read_only() as c:
            return [dto({"id": r["id"], "vendorMessageId": r["vendor_message_id"], "messageType": r["message_type"],
                         "content": r["content"], "createdAt": r["vendor_created_at"], "updatedAt": r["vendor_updated_at"]})
                    for r in db.rows(c, "SELECT id, vendor_message_id, message_type, content, vendor_created_at, vendor_updated_at "
                                        "FROM dbo.device_passthrough_messages WHERE (:t = 0 OR tenant_id = :t) AND device_id = :d "
                                        "AND message_type = :ty AND vendor_created_at >= :f AND vendor_created_at < :to "
                                        "ORDER BY vendor_created_at, id", t=t, d=dev, ty=type, f=times.to_db(frm),
                                        to=times.to_db(to))]

    def vendor_dto(m):
        return {"id": m.get("id"), "vendorMessageId": m.get("id"), "messageType": digits(m.get("messageType")),
                "content": m.get("content"), "createdAt": vt.parse(m.get("createTime")),
                "updatedAt": vt.parse(m.get("updateTime"))}

    def persist(lst):
        with db.transaction() as c:
            for m in lst:
                if m.get("id") and len(str(m["id"])) <= 40:
                    v = vendor_dto(m)
                    db.execute(c, "DELETE FROM dbo.device_passthrough_messages WHERE tenant_id = :t AND device_id = :d "
                                  "AND vendor_message_id = :m", t=t, d=dev, m=str(m["id"]))
                    db.execute(c, "INSERT INTO dbo.device_passthrough_messages (tenant_id, device_id, vendor_message_id, "
                                  "message_type, content, vendor_created_at, vendor_updated_at, synced_at) VALUES "
                                  "(:t, :d, :m, :ty, :co, :ca, :ua, :n)", t=t, d=dev, m=str(m["id"]), ty=v["messageType"],
                               co=v["content"], ca=times.to_db(v["createdAt"]), ua=times.to_db(v["updatedAt"]),
                               n=times.to_db(times.now()))
        return stored()

    def map_only(lst):
        return [dto({**vendor_dto(m), "id": None, "vendorMessageId": m.get("id")}) for m in lst]

    def local():
        rows = stored()
        return Local(rows, not rows, None)
    s = first.read(result, lambda lst: len(lst) == 0, persist, map_only, local)
    return envelope.sourced(s.data, s.total, s.info)
