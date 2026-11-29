"""Geofences (vendor /path/*) and their events. Vendor-first; every write succeeds at the vendor before local changes."""
from __future__ import annotations

import datetime as dt
import json
import re

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, field_validator, model_validator

from .. import db
from ..common import audit, envelope, paging, ranges, times
from ..common.errors import ApiException, ErrorCode
from ..common.util import blank_to_none, truncate
from ..security.deps import require
from ..security.principal import AuthPrincipal
from ..vendor import first
from ..vendor.api import bsj
from ..vendor.errors import require_write_success
from ..vendor.first import Local
from ..vendor.status import VendorResult

router = APIRouter(prefix="/api/v1/geofences", tags=["geofences"])

SHAPES = {"AREA": {"path_type": 0, "rules": {3, 14}, "min_points": 3},
          "LINE": {"path_type": 1, "rules": {1, 2, 5}, "min_points": 2}}
PALETTE = ["#1e90ff", "#00BCD4", "#43CF7C", "#F44336", "#FF9800", "#FFEB3B"]
DISPLAY_USAGE = {"TTS": 8, "VOICE": 32}
EVENT_TYPES = ("ENTER", "EXIT", "OVERSPEED", "OFFSET", "INCOMPLETE")


# ---- request models ---------------------------------------------------------------------------------------
class Point(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class SpeedLimit(BaseModel):
    timeRange: str | None = Field(None, pattern=r"^(\d{2}:\d{2}:\d{2}-\d{2}:\d{2}:\d{2})?$")
    speedLimitKmh: int = Field(ge=1, le=300)


class Broadcast(BaseModel):
    ruleType: int
    mode: str
    text: str | None = Field(None, max_length=200)
    voiceId: int | None = None
    vendorVoiceId: int | None = None
    playCount: int = Field(ge=1, le=10)

    @field_validator("mode")
    @classmethod
    def _m(cls, v):
        if v not in DISPLAY_USAGE:
            raise ValueError("mode must be TTS or VOICE")
        return v


class GeofenceRequest(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    shape: str
    ruleTypes: list[int] = Field(min_length=1)
    ruleParam: int | None = Field(None, ge=0, le=1)
    maxSpeed: int | None = Field(None, ge=1, le=300)
    speedLimit: SpeedLimit | None = None
    colorIndex: int | None = Field(None, ge=0, le=5)
    areaType: int | None = Field(None, ge=0, le=9)
    points: list[Point] = Field(min_length=1, max_length=500)
    bindType: str | None = None
    bindIds: list[int] | None = None
    threshold: int | None = Field(None, ge=0, le=100)
    broadcasts: list[Broadcast] | None = None

    @field_validator("shape")
    @classmethod
    def _s(cls, v):
        if v not in SHAPES:
            raise ValueError("shape must be AREA or LINE")
        return v

    @field_validator("bindType")
    @classmethod
    def _b(cls, v):
        if v is not None and v not in ("GROUP", "DEVICE"):
            raise ValueError("bindType must be GROUP or DEVICE")
        return v

    @model_validator(mode="after")
    def _blank(self):
        if not self.name.strip():
            raise ValueError("name must not be blank")
        return self


# ---- vendor <-> local mapping -----------------------------------------------------------------------------
def _color(v) -> str | None:
    if v is None or not str(v).strip():
        return None
    v = str(v).strip()
    if re.fullmatch(r"[0-5]", v):
        return PALETTE[int(v)]
    return v.lower() if re.fullmatch(r"#[0-9A-Fa-f]{6}", v) else None


def _rules(v) -> list[int]:
    out: list[int] = []
    for s in (v or "").split(","):
        s = s.strip()
        if re.fullmatch(r"\d{1,3}", s) and int(s) not in out:
            out.append(int(s))
    return out


def _speed_limit(s) -> dict | None:
    if not s or s.get("inSpeedLimit") is None or not re.fullmatch(r"\d{1,3}", str(s["inSpeedLimit"]).strip()):
        return None
    return {"timeRange": s.get("timeRange"), "speedLimitKmh": int(str(s["inSpeedLimit"]).strip())}


def _jload(v):
    try:
        return json.loads(v) if v else None
    except ValueError:
        return None


def _local_voice_id(conn, tenant_id, vendor_voice_id):
    if vendor_voice_id is None:
        return None
    return db.scalar(conn, "SELECT id FROM dbo.custom_voices WHERE tenant_id = :t AND vendor_voice_id = :v",
                     t=tenant_id, v=vendor_voice_id)


def _broadcast_dto(conn, tenant_id, b: dict) -> dict:
    mode = "VOICE" if b.get("displayUsage") == 32 else "TTS"
    return {"ruleType": b.get("ruleType"), "mode": mode, "text": b.get("text"),
            "voiceId": _local_voice_id(conn, tenant_id, b.get("voiceId")), "vendorVoiceId": b.get("voiceId"),
            "playCount": b.get("playCount")}


def _load_row(conn, tenant_id: int, gid: int) -> dict:
    r = db.one(conn, "SELECT * FROM dbo.geofences WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND deleted_at IS NULL",
               t=tenant_id, id=gid)
    if not r:
        raise ApiException.not_found("Geofence")
    return r


def _dto(conn, tenant_id: int, r: dict) -> dict:
    pts = db.rows(conn, "SELECT lat, lon FROM dbo.geofence_points WHERE geofence_id = :i ORDER BY seq", i=r["id"])
    binds = db.rows(conn, "SELECT target_type, target_id FROM dbo.geofence_bindings WHERE geofence_id = :i", i=r["id"])
    bind_type = (binds[0]["target_type"] if binds else
                 (None if r["select_type"] is None else "GROUP" if r["select_type"] == 0 else "DEVICE"))
    issued = _jload(r["issued"]) or []
    return {"id": r["id"], "vendorPathId": r["vendor_path_id"], "name": r["name"], "shape": r["shape_type"],
            "ruleTypes": _rules(r["rule_types"]), "ruleParam": r["rule_param"], "maxSpeed": r["max_speed"],
            "speedLimit": _speed_limit(_jload(r["param_text"])), "color": r["color"], "areaType": r["area_type"],
            "points": [{"lat": p["lat"], "lon": p["lon"]} for p in pts], "bindType": bind_type,
            "bindIds": [b["target_id"] for b in binds], "vendorSelectIds": r["select_ids"],
            "threshold": r["threshold"], "broadcasts": [_broadcast_dto(conn, tenant_id, b) for b in issued],
            "global": None if r["is_global"] is None else bool(r["is_global"]),
            "syncedAt": None if r["synced_at"] is None else times.format_api(times.as_utc(r["synced_at"]))}


def _unsaved(conn, tenant_id: int, p: dict) -> dict:
    sel = p.get("selectType")
    return {"id": None, "vendorPathId": p.get("pathId"), "name": p.get("pathName"),
            "shape": "LINE" if p.get("pathType") == 1 else "AREA", "ruleTypes": _rules(p.get("ruleType")),
            "ruleParam": p.get("param"), "maxSpeed": p.get("maxSpeed"), "speedLimit": _speed_limit(p.get("paramText")),
            "color": _color(p.get("color")), "areaType": p.get("areaType") or 0,
            "points": [{"lat": x["oriLat"], "lon": x["oriLon"]} for x in p.get("pointList") or []
                       if x.get("oriLat") is not None and x.get("oriLon") is not None],
            "bindType": None if sel is None else "GROUP" if sel == 0 else "DEVICE", "bindIds": [],
            "vendorSelectIds": p.get("selectIds"), "threshold": p.get("threshold"),
            "broadcasts": [_broadcast_dto(conn, tenant_id, b) for b in p.get("issued") or []],
            "global": None if p.get("global") is None else p["global"] == 1, "syncedAt": None}


def _upsert(conn, tenant_id: int, created_by, v: dict) -> int:
    """Insert or update by (tenant, vendor_path_id); NULL values keep the stored column (COALESCE), like the MERGE."""
    now = times.to_db(times.now())
    cols = {"name": truncate(v.get("name"), 150), "shape_type": v.get("shape"), "color": v.get("color"),
            "area_type": v.get("area_type"), "rule_types": truncate(v.get("rule_types"), 30),
            "rule_param": v.get("rule_param"), "max_speed": v.get("max_speed"),
            "param_text": truncate(v.get("param_text"), 400), "select_type": v.get("select_type"),
            "select_ids": v.get("select_ids"), "threshold": v.get("threshold"), "issued": v.get("issued"),
            "is_global": v.get("is_global"), "vendor_user_id": v.get("vendor_user_id")}
    ex = db.one(conn, "SELECT id FROM dbo.geofences WHERE tenant_id = :t AND vendor_path_id = :p", t=tenant_id,
                p=v["vendor_path_id"])
    if ex:
        sets = ", ".join(f"{k} = COALESCE(:{k}, {k})" for k in cols)
        db.execute(conn, f"UPDATE dbo.geofences SET {sets}, synced_at = :now, updated_at = :now, deleted_at = NULL "
                         "WHERE id = :id", id=ex["id"], now=now, **cols)
        return ex["id"]
    vals = {**cols, "tenant_id": tenant_id, "vendor_path_id": v["vendor_path_id"], "created_by": created_by,
            "synced_at": now, "created_at": now, "updated_at": now}
    vals["name"] = vals["name"] or f"Fence {v['vendor_path_id']}"
    vals["shape_type"] = vals["shape_type"] or "AREA"
    vals["color"] = vals["color"] or "#1e90ff"
    vals["area_type"] = vals["area_type"] if vals["area_type"] is not None else 0
    return db.insert_returning_id(conn, "geofences", vals)


def _replace_points(conn, gid: int, pts: list[tuple[float, float]]) -> None:
    db.execute(conn, "DELETE FROM dbo.geofence_points WHERE geofence_id = :i", i=gid)
    for seq, (lat, lon) in enumerate(pts, 1):
        db.execute(conn, "INSERT INTO dbo.geofence_points (geofence_id, seq, lon, lat) VALUES (:i, :s, :lo, :la)",
                   i=gid, s=seq, lo=lon, la=lat)


def _replace_bindings(conn, gid: int, binds: list[tuple[str, int]]) -> None:
    db.execute(conn, "DELETE FROM dbo.geofence_bindings WHERE geofence_id = :i", i=gid)
    for ty, tid in dict.fromkeys(binds):
        db.execute(conn, "INSERT INTO dbo.geofence_bindings (geofence_id, target_type, target_id) VALUES (:i, :t, :x)",
                   i=gid, t=ty, x=tid)


def _local_bindings(conn, tenant_id: int, select_type: int, select_ids: str) -> list[tuple[str, int]]:
    out = []
    for raw in select_ids.split(","):
        s = raw.strip()
        if not re.fullmatch(r"\d{1,18}", s):
            continue
        if select_type == 0:
            r = db.one(conn, "SELECT id FROM dbo.device_groups WHERE tenant_id = :t AND vendor_group_id = :v "
                             "AND deleted_at IS NULL", t=tenant_id, v=int(s))
            if r:
                out.append(("GROUP", r["id"]))
        else:
            r = db.one(conn, "SELECT id FROM dbo.devices WHERE tenant_id = :t AND vendor_vehicle_id = :v "
                             "AND deleted_at IS NULL", t=tenant_id, v=int(s))
            if r:
                out.append(("DEVICE", r["id"]))
    return out


def _store(conn, tenant_id: int, created_by, p: dict) -> int:
    area = p.get("areaType")
    gid = _upsert(conn, tenant_id, created_by, {
        "vendor_path_id": p["pathId"], "name": p.get("pathName"), "shape": "LINE" if p.get("pathType") == 1 else "AREA",
        "color": _color(p.get("color")), "area_type": area if area is not None and 0 <= area <= 9 else None,
        "rule_types": p.get("ruleType"), "rule_param": p.get("param"), "max_speed": p.get("maxSpeed"),
        "param_text": json.dumps(p["paramText"]) if p.get("paramText") is not None else None,
        "select_type": p.get("selectType"), "select_ids": p.get("selectIds"), "threshold": p.get("threshold"),
        "issued": json.dumps(p["issued"]) if p.get("issued") else None,
        "is_global": None if p.get("global") is None else p["global"] == 1, "vendor_user_id": p.get("userId")})
    pl = p.get("pointList") or []
    if pl:
        pts = [(x["oriLat"], x["oriLon"]) for x in sorted(pl, key=lambda x: x.get("pointId") or 0)
               if x.get("oriLat") is not None and x.get("oriLon") is not None
               and abs(x["oriLat"]) <= 90 and abs(x["oriLon"]) <= 180]
        _replace_points(conn, gid, pts)
    if p.get("selectType") is not None and p.get("selectIds") is not None:
        _replace_bindings(conn, gid, _local_bindings(conn, tenant_id, p["selectType"], p["selectIds"]))
    return gid


def _active(conn, tenant_id: int, shape: str | None, like: str | None) -> list[dict]:
    return db.rows(conn, "SELECT * FROM dbo.geofences WHERE (:t = 0 OR tenant_id = :t) AND deleted_at IS NULL "
                         "AND (:s IS NULL OR shape_type = :s) AND (:n IS NULL OR name LIKE :n) ORDER BY name, id",
                   t=tenant_id, s=shape, n=None if like is None else f"%{like}%")


# ---- reads ------------------------------------------------------------------------------------------------
@router.get("")
def list_geofences(shape: str | None = None, name: str | None = None, me: AuthPrincipal = Depends(require("geofence.read"))):
    if shape is not None and shape not in SHAPES:
        raise ApiException(ErrorCode.INVALID_VALUE, "shape must be AREA or LINE")
    t = me.tenant_id
    q: dict = {"queryType": 0 if shape is None else 1 if shape == "AREA" else 2}
    like = blank_to_none(name.strip() if name else None)
    if like:
        q["name"] = like
    complete = shape is None and like is None

    def persist(data):
        seen = []
        with db.transaction() as c:
            for p in data:
                if p.get("pathId") is None:
                    continue
                seen.append(p["pathId"])
                _store(c, t, None, p)
            if complete:
                keep = seen or [-1]
                marks = ", ".join(f":k{i}" for i in range(len(keep)))
                db.execute(c, "UPDATE dbo.geofences SET deleted_at = :now WHERE (:t = 0 OR tenant_id = :t) AND "
                              "deleted_at IS NULL AND vendor_path_id IS NOT NULL AND vendor_path_id NOT IN (" + marks + ")",
                           now=times.to_db(times.now()), t=t, **{f"k{i}": v for i, v in enumerate(keep)})
            return [_dto(c, t, r) for r in _active(c, t, shape, like)
                    if r["vendor_path_id"] is not None and r["vendor_path_id"] in seen]

    def map_only(data):
        with db.read_only() as c:
            return [_unsaved(c, t, p) for p in data]

    def local():
        with db.read_only() as c:
            items = [_dto(c, t, r) for r in _active(c, t, shape, like)]
        return Local(items, not items, None)
    s = first.read(bsj.path_list(t, q), lambda d: len(d) == 0, persist, map_only, local)
    return envelope.sourced(s.data, len(s.data), s.info)


@router.get("/events")
def events(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
           geofenceId: int | None = None, deviceId: int | None = None, eventType: str | None = None,
           pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
           me: AuthPrincipal = Depends(require("geofence.read"))):
    where, p, _ = _event_where(me.tenant_id, frm, to, geofenceId, deviceId, eventType)
    with db.read_only() as c:
        total = int(db.scalar(c, "SELECT COUNT(*) " + where, **p) or 0)
        rows = db.rows(c, "SELECT e.id, e.geofence_id, g.name AS geofence_name, e.device_id, d.name AS device_name, "
                          "d.terminal_no, e.event_type, e.event_time, e.lat, e.lon, e.speed_kmh, e.duration_sec " + where +
                       " " + db.page_clause(c.dialect.name, "e.event_time DESC, e.id DESC",
                                            paging.offset(pageNumber, pageSize), pageSize), **p)
    items = [{"id": r["id"], "geofenceId": r["geofence_id"], "geofenceName": r["geofence_name"],
              "deviceId": r["device_id"], "deviceName": r["device_name"], "terminalNo": r["terminal_no"],
              "eventType": r["event_type"], "eventTime": times.format_api(times.as_utc(r["event_time"])),
              "lat": r["lat"], "lon": r["lon"], "speedKmh": r["speed_kmh"], "durationSec": r["duration_sec"]} for r in rows]
    return envelope.page(items, total)


def _event_where(tenant_id, frm, to, geofence_id, device_id, event_type):
    if event_type is not None and event_type not in EVENT_TYPES:
        raise ApiException(ErrorCode.INVALID_VALUE, "eventType must be one of " + ", ".join(EVENT_TYPES))
    rng = ranges.of(frm, to, dt.timedelta(days=7), dt.timedelta(days=92))
    where = ("FROM dbo.geofence_events e JOIN dbo.geofences g ON g.id = e.geofence_id JOIN dbo.devices d ON d.id = e.device_id "
             "WHERE (:t = 0 OR e.tenant_id = :t) AND e.event_time >= :f AND e.event_time < :to "
             "AND (:g IS NULL OR e.geofence_id = :g) AND (:d IS NULL OR e.device_id = :d) AND (:ty IS NULL OR e.event_type = :ty)")
    return where, {"t": tenant_id, "f": times.to_db(rng.start), "to": times.to_db(rng.end), "g": geofence_id,
                   "d": device_id, "ty": event_type}, rng


@router.get("/events/summary")
def events_summary(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
                   geofenceId: int | None = None, deviceId: int | None = None,
                   me: AuthPrincipal = Depends(require("geofence.read"))):
    where, p, rng = _event_where(me.tenant_id, frm, to, geofenceId, deviceId, None)
    by = {t: 0 for t in sorted(EVENT_TYPES)}
    with db.read_only() as c:
        for r in db.rows(c, "SELECT e.event_type, COUNT(*) AS n " + where + " GROUP BY e.event_type", **p):
            by[r["event_type"]] = int(r["n"])
    return envelope.ok({"from": times.format_api(rng.start), "to": times.format_api(rng.end), "byType": by})


@router.get("/{gid}")
def get_geofence(gid: int, me: AuthPrincipal = Depends(require("geofence.read"))):
    t = me.tenant_id
    with db.read_only() as c:
        local_row = _load_row(c, t, gid)
    result = (VendorResult.not_linked() if local_row["vendor_path_id"] is None
              else bsj.path_one(t, local_row["vendor_path_id"]))

    def persist(p):
        with db.transaction() as c:
            return _dto(c, t, _load_row(c, t, _store(c, t, None, p)))

    def map_only(p):
        with db.read_only() as c:
            return _unsaved(c, t, p)

    def local():
        with db.read_only() as c:
            return Local(_dto(c, t, local_row), False, times.as_utc(local_row["synced_at"]))
    s = first.read(result, lambda p: p.get("pathId") is None, persist, map_only, local)
    return envelope.sourced(s.data, s.total, s.info)


# ---- writes -----------------------------------------------------------------------------------------------
def _vendor_select_ids(conn, tenant_id: int, bind_type: str, ids: list[int]) -> str:
    out = []
    for i in dict.fromkeys(ids):
        if bind_type == "GROUP":
            r = db.one(conn, "SELECT vendor_group_id AS v FROM dbo.device_groups WHERE id = :i AND tenant_id = :t "
                             "AND deleted_at IS NULL", i=i, t=tenant_id)
            if not r:
                raise ApiException.not_found("Group")
        else:
            r = db.one(conn, "SELECT vendor_vehicle_id AS v FROM dbo.devices WHERE id = :i AND tenant_id = :t "
                             "AND deleted_at IS NULL", i=i, t=tenant_id)
            if not r:
                raise ApiException.not_found("Device")
        if r["v"] is None:
            raise ApiException(ErrorCode.INVALID_REFERENCE, f"{bind_type} {i} is not linked to the vendor")
        out.append(str(r["v"]))
    return ",".join(out)


def _need(cond: bool, value, message: str):
    if cond and value is None:
        raise ApiException(ErrorCode.INVALID_VALUE, message)


def _write_body(tenant_id: int, path_id: int | None, req: GeofenceRequest) -> dict:
    shape = SHAPES[req.shape]
    rules = sorted(set(req.ruleTypes))
    if not set(rules) <= shape["rules"]:
        raise ApiException(ErrorCode.INVALID_VALUE, f"{req.shape} fences support ruleTypes {sorted(shape['rules'])}")
    if len(req.points) < shape["min_points"]:
        raise ApiException(ErrorCode.INVALID_VALUE, f"{req.shape} fences need at least {shape['min_points']} points")
    _need(3 in rules, req.ruleParam, "ruleParam (0 no driving out, 1 no driving in) is required for rule 3")
    _need(1 in rules, req.maxSpeed, "maxSpeed is required for rule 1")
    _need(14 in rules, req.speedLimit, "speedLimit is required for rule 14")
    _need(5 in rules, req.threshold, "threshold is required for rule 5")
    if (req.bindType is None) != (not req.bindIds):
        raise ApiException(ErrorCode.INVALID_VALUE, "bindType and bindIds must be given together")
    issued, select_ids = [], None
    with db.read_only() as c:
        for b in req.broadcasts or []:
            if b.ruleType not in rules:
                raise ApiException(ErrorCode.INVALID_VALUE, "A broadcast ruleType must be one of the fence ruleTypes")
            vv = None
            if b.mode == "VOICE":
                if b.voiceId is None:
                    raise ApiException(ErrorCode.INVALID_VALUE, "voiceId is required for VOICE broadcasts")
                row = db.one(c, "SELECT vendor_voice_id FROM dbo.custom_voices WHERE tenant_id = :t AND id = :i",
                             t=tenant_id, i=b.voiceId)
                if not row:
                    raise ApiException.not_found("Voice")
                if row["vendor_voice_id"] is None:
                    raise ApiException(ErrorCode.INVALID_REFERENCE, "The voice is not linked to the vendor")
                vv = row["vendor_voice_id"]
            elif not (b.text or "").strip():
                raise ApiException(ErrorCode.INVALID_VALUE, "text is required for TTS broadcasts")
            issued.append({k: v for k, v in {"ruleType": b.ruleType, "text": b.text.strip() if b.mode == "TTS" else None,
                                             "displayUsage": DISPLAY_USAGE[b.mode], "playCount": b.playCount,
                                             "voiceId": vv}.items() if v is not None})
        if req.bindType:
            select_ids = _vendor_select_ids(c, tenant_id, req.bindType, req.bindIds)
    limit = None
    if req.speedLimit:
        limit = {"timeRange": req.speedLimit.timeRange or "", "inSpeedLimit": str(req.speedLimit.speedLimitKmh)}
    body = {"pathId": path_id, "pathName": req.name.strip(), "pathType": shape["path_type"],
            "ruleType": ",".join(map(str, rules)), "param": req.ruleParam if 3 in rules else None,
            "maxSpeed": req.maxSpeed if 1 in rules else None, "paramText": limit if 14 in rules else None,
            "color": str(req.colorIndex or 0), "areaType": req.areaType or 0,
            "pointList": [{"oriLon": p.lon, "oriLat": p.lat} for p in req.points],
            "selectType": None if req.bindType is None else 0 if req.bindType == "GROUP" else 1,
            "selectIds": select_ids, "issued": issued or None, "threshold": req.threshold if 5 in rules else None}
    return {k: v for k, v in body.items() if v is not None}


def _bindings(req: GeofenceRequest) -> list[tuple[str, int]]:
    return [] if not req.bindType or not req.bindIds else [(req.bindType, i) for i in dict.fromkeys(req.bindIds)]


@router.post("")
def create(req: GeofenceRequest, me: AuthPrincipal = Depends(require("geofence.create"))):
    t = me.require_tenant()
    body = _write_body(t, None, req)
    require_write_success(bsj.path_add(t, body))
    name = req.name.strip()
    listed = bsj.path_list(t, {"queryType": 1 if req.shape == "AREA" else 2, "name": name})
    created = None
    if listed.is_success and listed.data:
        with db.read_only() as c:
            known = {r["vendor_path_id"] for r in db.rows(c, "SELECT vendor_path_id FROM dbo.geofences WHERE tenant_id = :t", t=t)}
        cands = [p for p in listed.data if p.get("pathId") is not None and p.get("pathName") == name
                 and p["pathId"] not in known]
        created = max(cands, key=lambda p: p["pathId"]) if cands else None
    if created is None:
        with db.transaction() as c:
            audit.record(c, t, me.user_id, "GEOFENCE_CREATE", "GEOFENCE", None, None, {"name": req.name})
        raise ApiException(ErrorCode.VENDOR_OUTCOME_UNKNOWN,
                           "The vendor accepted the fence but it could not be found yet; list the fences before retrying")
    full = bsj.path_one(t, created["pathId"])
    use_full = full.is_success and full.data and full.data.get("pathId") is not None
    stored = full.data if use_full else created
    with db.transaction() as c:
        gid = _store(c, t, me.user_id, stored)
        if not use_full:
            _replace_bindings(c, gid, _bindings(req))
        audit.record(c, t, me.user_id, "GEOFENCE_CREATE", "GEOFENCE", gid, None,
                     {"name": req.name, "vendorPathId": created["pathId"]})
        return envelope.created(_dto(c, t, _load_row(c, t, gid)))


@router.put("/{gid}")
def update(gid: int, req: GeofenceRequest, me: AuthPrincipal = Depends(require("geofence.update"))):
    t = me.tenant_id
    with db.read_only() as c:
        local_row = _load_row(c, t, gid)
    t = local_row["tenant_id"]
    if local_row["vendor_path_id"] is None:
        raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, "This fence is not linked to the vendor; no change was made")
    body = _write_body(t, local_row["vendor_path_id"], req)
    require_write_success(bsj.path_modify(t, body))
    full = bsj.path_one(t, local_row["vendor_path_id"])
    with db.transaction() as c:
        if full.is_success and full.data and full.data.get("pathId") is not None:
            _store(c, t, None, full.data)
        else:
            _upsert(c, t, None, {
                "vendor_path_id": local_row["vendor_path_id"], "name": body["pathName"], "shape": req.shape,
                "color": PALETTE[req.colorIndex or 0], "area_type": body["areaType"], "rule_types": body["ruleType"],
                "rule_param": body.get("param"), "max_speed": body.get("maxSpeed"),
                "param_text": json.dumps(body["paramText"]) if body.get("paramText") else None,
                "select_type": body.get("selectType"), "select_ids": body.get("selectIds"),
                "threshold": body.get("threshold"), "issued": json.dumps(body["issued"]) if body.get("issued") else None})
            _replace_points(c, gid, [(p.lat, p.lon) for p in req.points])
            _replace_bindings(c, gid, _bindings(req))
        audit.record(c, t, me.user_id, "GEOFENCE_UPDATE", "GEOFENCE", gid, {"name": local_row["name"]}, {"name": req.name})
        return envelope.ok(_dto(c, t, _load_row(c, t, gid)))


@router.delete("/{gid}")
def delete(gid: int, me: AuthPrincipal = Depends(require("geofence.delete"))):
    t = me.tenant_id
    with db.read_only() as c:
        local_row = _load_row(c, t, gid)
    t = local_row["tenant_id"]
    if local_row["vendor_path_id"] is not None:
        require_write_success(bsj.path_remove(t, local_row["vendor_path_id"]))
    with db.transaction() as c:
        db.execute(c, "UPDATE dbo.geofences SET deleted_at = :now WHERE id = :id", now=times.to_db(times.now()), id=gid)
        audit.record(c, t, me.user_id, "GEOFENCE_DELETE", "GEOFENCE", gid,
                     {"name": local_row["name"], "vendorPathId": str(local_row["vendor_path_id"])}, None)
    return envelope.ok(None)
