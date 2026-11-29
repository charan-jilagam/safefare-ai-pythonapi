"""Alarms (BSJ 5.1 AI/ADAS, 5.4 recent routine, 5.8 routine by range): vendor-first, stored idempotently."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re

from fastapi import APIRouter, Depends, Query

from .. import db
from ..common import envelope, paging, times
from ..common.errors import ApiException, ErrorCode
from ..common.util import in_clause
from ..config import get_settings, parse_duration
from ..security.deps import require
from ..security.principal import AuthPrincipal
from ..vendor import first, media
from ..vendor.api import bsj
from ..vendor.first import Local
from ..vendor.status import FallbackReason, VendorResult
from ..vendor.times import VendorTimes
from . import devices_repo, notifications, reference

router = APIRouter(prefix="/api/v1/alarms", tags=["alarms"])

AI, ROUTINE = "AI", "ROUTINE"
CATEGORIES = {AI: (1, 2, 4, 5), ROUTINE: (3,)}           # AlarmType.CATEGORY_GENERAL = 3
MAX_RANGE = dt.timedelta(days=31)
_SECONDS = re.compile(r"^(\d+)\s*s$")


def _vt() -> VendorTimes:
    return VendorTimes(get_settings().vendor_time_zone)


def seconds(v: str | None) -> int | None:
    m = _SECONDS.match(v.strip()) if v else None
    return int(m.group(1)) if m else None


def parse_float(v) -> float | None:
    try:
        return None if v is None or str(v).strip() == "" else float(str(v).strip())
    except ValueError:
        return None


def lon_lat(v: str | None):
    if not v or "," not in v:
        return None
    a, b = v.split(",", 1)
    lon, lat = parse_float(a), parse_float(b)
    return None if lon is None or lat is None or not -90 <= lat <= 90 or not -180 <= lon <= 180 else (lon, lat)


def synthetic_id(terminal: str, label: str, start: str) -> str:
    return "R" + hashlib.sha256(f"{terminal}|{label}|{start}".encode()).hexdigest()[:39]


def _fmt(v):
    return None if v is None else times.format_api(times.as_utc(v))


# ---- types ------------------------------------------------------------------------------------------------
def ensure_alarm_types(tenant_id: int) -> None:
    with db.read_only() as c:
        have = db.scalar(c, "SELECT COUNT(*) FROM dbo.alarm_types")
    if have:
        return
    r = bsj.alarm_types(tenant_id, 0)
    if r.is_success and r.data:
        with db.transaction() as c:
            reference.upsert_alarm_types(c, r.data)


def active_type_ids(conn, categories) -> list[int]:
    marks, p = in_clause("c", categories)
    return [r["id"] for r in db.rows(conn, f"SELECT id FROM dbo.alarm_types WHERE is_active = 1 AND category IN ({marks}) "
                                           "ORDER BY id", **p)]


def _routine_types_by_label(conn) -> dict:
    groups: dict[str, list] = {}
    for r in db.rows(conn, "SELECT id, label, default_severity FROM dbo.alarm_types WHERE category = 3"):
        groups.setdefault((r["label"] or "").strip().lower(), []).append(r)
    return {k: v[0] for k, v in groups.items() if len(v) == 1}


# ---- storing ----------------------------------------------------------------------------------------------
def _find_alarm(conn, t, vendor_id, time_):
    return db.one(conn, "SELECT id FROM dbo.alarms WHERE tenant_id = :t AND vendor_alarm_id = :v AND alarm_time = :at",
                  t=t, v=vendor_id, at=times.to_db(time_))


def _add_media(conn, t, alarm_id, time_, kind, url):
    if not url or not url.strip() or len(url) > 1000:
        return
    hint = " WITH (UPDLOCK, HOLDLOCK)" if conn.dialect.name == "mssql" else ""
    db.execute(conn, "INSERT INTO dbo.alarm_media (tenant_id, alarm_id, alarm_time, media_type, vendor_url, status) "
                     "SELECT :t, :a, :at, :k, :u, 'PENDING' WHERE NOT EXISTS (SELECT 1 FROM dbo.alarm_media" + hint +
                     " WHERE alarm_id = :a AND alarm_time = :at AND media_type = :k AND vendor_url = :u)",
               t=t, a=alarm_id, at=times.to_db(time_), k=kind, u=url)


def _new(alarm_id, device, type_id, name, alarm_time, vendor_time, severity) -> dict:
    return {"alarmId": alarm_id, "deviceId": device["id"], "deviceName": device["name"], "terminalNo": device["terminal_no"],
            "alarmTypeId": type_id, "alarmName": name, "alarmTime": alarm_time, "vendorAlarmTime": vendor_time,
            "severity": severity}


def store_adas(conn, t, a: dict, by_terminal: dict, created: list) -> dict:
    vt = _vt()
    device = by_terminal.get(a.get("deviceId")) if a.get("deviceId") else None
    time_ = times.millis(vt.parse(a.get("alarmTime")))
    type_ = db.one(conn, "SELECT id, label, default_severity FROM dbo.alarm_types WHERE id = :i", i=a["alarmType"]) \
        if a.get("alarmType") is not None else None
    vid = a.get("alarmId")
    if not device or time_ is None or not type_ or not vid or len(vid) > 40:
        return _adas_dto(None, a, device, None)
    row = _find_alarm(conn, t, vid, time_)
    has_media = bool((a.get("aviPath") or "").strip() or (a.get("imagePath") or "").strip())
    vals = dict(sp=parse_float(a.get("speed")), la=parse_float(a.get("lat")), lo=parse_float(a.get("lon")),
                du=seconds(a.get("duration")), raw=json.dumps(a, default=str))
    if row is None:
        aid = db.insert_returning_id(conn, "alarms", {
            "tenant_id": t, "device_id": device["id"], "alarm_type_id": type_["id"], "vendor_alarm_id": vid,
            "alarm_time": times.to_db(time_), "severity": type_["default_severity"], "source": 1,
            "speed_kmh": vals["sp"], "lat": vals["la"], "lon": vals["lo"], "duration_seconds": vals["du"],
            "media_status": "PENDING" if has_media else "NONE", "handling_status": "NEW", "raw_payload": vals["raw"],
            "ingested_at": times.to_db(times.now())})
        created.append(_new(aid, device, type_["id"], a.get("alarmName") if (a.get("alarmName") or "").strip()
                            else type_["label"], times.as_utc(time_), a.get("alarmTime"), type_["default_severity"]))
    else:
        aid = row["id"]
        db.execute(conn, "UPDATE dbo.alarms SET speed_kmh=:sp, lat=:la, lon=:lo, duration_seconds=:du, raw_payload=:raw, "
                         "media_status = CASE WHEN :hm = 0 AND media_status = 'PENDING' THEN 'NONE' ELSE media_status END "
                         "WHERE id = :id", id=aid, hm=int(has_media), **vals)
    _add_media(conn, t, aid, time_, "VIDEO", (a.get("aviPath") or None))
    _add_media(conn, t, aid, time_, "IMAGE", (a.get("imagePath") or None))
    stored = db.one(conn, "SELECT id, severity, handling_status FROM dbo.alarms WHERE id = :i", i=aid)
    return _adas_dto(stored, a, device, vt)


def _adas_dto(stored, a, device, vt) -> dict:
    vt = vt or _vt()
    return {"id": stored["id"] if stored else None, "vendorAlarmId": a.get("alarmId"),
            "deviceId": device["id"] if device else None, "terminalNo": a.get("deviceId"),
            "deviceName": a.get("deviceName"), "alarmTypeId": a.get("alarmType"), "alarmName": a.get("alarmName"),
            "alarmTime": _fmt(times.millis(vt.parse(a.get("alarmTime")))), "vendorAlarmTime": a.get("alarmTime"),
            "endedAt": None, "severity": stored["severity"] if stored else None, "speedKmh": parse_float(a.get("speed")),
            "lat": parse_float(a.get("lat")), "lon": parse_float(a.get("lon")), "durationSeconds": seconds(a.get("duration")),
            "videoUrl": media.resolve(a.get("aviPath")), "imageUrl": media.resolve(a.get("imagePath")),
            "handlingStatus": stored["handling_status"] if stored else None}


def store_routine(conn, t, a: dict, by_terminal: dict, by_label: dict, created: list) -> dict:
    vt = _vt()
    device = by_terminal.get(a.get("deviceId")) if a.get("deviceId") else None
    time_ = times.millis(vt.parse(a.get("startTime")))
    label = (a.get("alarmType") or "").strip()
    type_ = by_label.get(label.lower()) if label else None
    if not device or time_ is None or not type_:
        return _routine_dto(None, a, device, type_, vt)
    key = synthetic_id(a["deviceId"], a["alarmType"], a["startTime"])
    row = _find_alarm(conn, t, key, time_)
    ll = lon_lat(a.get("lonAndLat"))
    ended = times.millis(vt.parse(a.get("endTime")))
    ended_db = times.to_db(ended) if ended is not None and times.as_utc(ended) >= times.as_utc(time_) else None
    vals = dict(sp=parse_float(a.get("speed")), la=ll[1] if ll else None, lo=ll[0] if ll else None,
                du=seconds(a.get("timeOfDuration")), raw=json.dumps(a, default=str))
    if row is None:
        aid = db.insert_returning_id(conn, "alarms", {
            "tenant_id": t, "device_id": device["id"], "alarm_type_id": type_["id"], "vendor_alarm_id": key,
            "alarm_time": times.to_db(time_), "severity": type_["default_severity"], "source": 1, "speed_kmh": vals["sp"],
            "lat": vals["la"], "lon": vals["lo"], "ended_at": ended_db, "duration_seconds": vals["du"],
            "media_status": "NONE", "handling_status": "NEW", "raw_payload": vals["raw"],
            "ingested_at": times.to_db(times.now())})
        created.append(_new(aid, device, type_["id"], label, times.as_utc(time_), a.get("startTime"),
                            type_["default_severity"]))
    else:
        aid = row["id"]
        db.execute(conn, "UPDATE dbo.alarms SET speed_kmh=:sp, lat=COALESCE(:la, lat), lon=COALESCE(:lo, lon), "
                         "ended_at=COALESCE(:en, ended_at), duration_seconds=:du, raw_payload=:raw WHERE id=:id",
                   id=aid, en=ended_db, **vals)
    stored = db.one(conn, "SELECT id, vendor_alarm_id, ended_at, severity, handling_status FROM dbo.alarms WHERE id = :i", i=aid)
    return _routine_dto(stored, a, device, type_, vt)


def _routine_dto(stored, a, device, type_, vt) -> dict:
    ll = lon_lat(a.get("lonAndLat"))
    return {"id": stored["id"] if stored else None, "vendorAlarmId": stored["vendor_alarm_id"] if stored else None,
            "deviceId": device["id"] if device else None, "terminalNo": a.get("deviceId"),
            "deviceName": a.get("deviceName"), "alarmTypeId": type_["id"] if type_ else None,
            "alarmName": a.get("alarmType"), "alarmTime": _fmt(times.millis(vt.parse(a.get("startTime")))),
            "vendorAlarmTime": a.get("startTime"), "endedAt": _fmt(stored["ended_at"]) if stored else None,
            "severity": stored["severity"] if stored else None, "speedKmh": parse_float(a.get("speed")),
            "lat": ll[1] if ll else None, "lon": ll[0] if ll else None, "durationSeconds": seconds(a.get("timeOfDuration")),
            "videoUrl": None, "imageUrl": None, "handlingStatus": stored["handling_status"] if stored else None}


# ---- notifications for new alarms -------------------------------------------------------------------------
def notify_new(conn, tenant_id: int, kind: str, created: list[dict]) -> int:
    s = get_settings()
    if not s.alarm_alerts_enabled or not created:
        return 0
    cutoff = times.now() - parse_duration(s.alarm_alerts_max_age)
    recent = sorted((a for a in created if a["alarmTime"] >= cutoff), key=lambda a: a["alarmTime"])
    if not recent:
        return 0
    roles = [r.strip() for r in s.alarm_alerts_roles.split(",") if r.strip()]
    users = notifications.users_with_roles(conn, tenant_id, roles)
    type_ = notifications.TYPE_AI_EVENT if kind == AI else notifications.TYPE_ALARM
    sent = 0
    for a in recent:
        title = f"{a['deviceName']}:{a['alarmName']}"
        body = f"{a['deviceName']} ({a['terminalNo']}) {a['alarmName']} at {a['vendorAlarmTime']}"
        details = {"kind": kind, "alarmId": a["alarmId"], "deviceId": a["deviceId"], "deviceName": a["deviceName"],
                   "terminalNo": a["terminalNo"], "alarmTypeId": a["alarmTypeId"], "alarmName": a["alarmName"],
                   "alarmTime": times.format_api(a["alarmTime"]), "vendorAlarmTime": a["vendorAlarmTime"]}
        for u in users:
            notifications.notify(conn, tenant_id, u, type_, a["severity"], title, body, "ALARM", a["alarmId"], details)
            sent += 1
    return sent


# ---- search -----------------------------------------------------------------------------------------------
def _targets(tenant_id, device_ids):
    s = get_settings()
    with db.read_only() as c:
        return devices_repo.resolve(c, tenant_id, device_ids, s.vendor_max_query_devices, all_if_empty=True)


def _local_search(tenant_id, kind, frm, to, type_ids, device_ids, by_terminal, page_no, size):
    cats, cp = in_clause("c", CATEGORIES[kind])
    where = ["(:t = 0 OR a.tenant_id = :t)", "a.alarm_time >= :f", "a.alarm_time <= :to",
             f"a.alarm_type_id IN (SELECT id FROM dbo.alarm_types WHERE category IN ({cats}))"]
    p = {"t": tenant_id, "f": times.to_db(frm) if frm else None, "to": times.to_db(to) if to else None, **cp}
    if type_ids:
        m, tp = in_clause("ty", type_ids)
        where.append(f"a.alarm_type_id IN ({m})"); p.update(tp)
    if device_ids:
        m, dp = in_clause("dv", device_ids)
        where.append(f"a.device_id IN ({m})"); p.update(dp)
    w = " AND ".join(where)
    with db.read_only() as c:
        total = int(db.scalar(c, f"SELECT COUNT(*) FROM dbo.alarms a WHERE {w}", **p) or 0)
        rows = db.rows(c, "SELECT a.* FROM dbo.alarms a WHERE " + w + " " + db.page_clause(
            c.dialect.name, "a.alarm_time DESC, a.id DESC", paging.offset(page_no, size), size), **p)
        tm = {r["id"]: r["label"] for r in db.rows(c, "SELECT id, label FROM dbo.alarm_types")}
        ids = [r["id"] for r in rows]
        links: dict = {}
        if ids:
            m, ip = in_clause("al", ids)
            for r in db.rows(c, f"SELECT alarm_id, media_type, vendor_url FROM dbo.alarm_media WHERE alarm_id IN ({m}) "
                                "AND vendor_url IS NOT NULL", **ip):
                links.setdefault(r["alarm_id"], {})[r["media_type"]] = media.resolve(r["vendor_url"])
        by_id = {d["id"]: d for d in by_terminal.values()}
    out = []
    for r in rows:
        d = by_id.get(r["device_id"]) or {}
        lk = links.get(r["id"], {})
        out.append({"id": r["id"], "vendorAlarmId": r["vendor_alarm_id"], "deviceId": r["device_id"],
                    "terminalNo": d.get("terminal_no"), "deviceName": d.get("name"), "alarmTypeId": r["alarm_type_id"],
                    "alarmName": tm.get(r["alarm_type_id"]), "alarmTime": _fmt(r["alarm_time"]), "vendorAlarmTime": None,
                    "endedAt": _fmt(r["ended_at"]), "severity": r["severity"], "speedKmh": r["speed_kmh"], "lat": r["lat"],
                    "lon": r["lon"], "durationSeconds": r["duration_seconds"], "videoUrl": lk.get("VIDEO"),
                    "imageUrl": lk.get("IMAGE"), "handlingStatus": r["handling_status"]})
    return out, total


def _run(tenant_id, kind, frm, to, type_ids, device_ids, page_no, size, endpoint, vendor_from, vendor_to):
    targets = devices_repo.linked(_targets(tenant_id, device_ids))
    if not targets:
        return first.Sourced([], 0, first.DataSourceInfo.local(FallbackReason.NOT_LINKED_TO_VENDOR, None))
    ensure_alarm_types(tenant_id)
    with db.read_only() as c:
        tids = type_ids or active_type_ids(c, CATEGORIES[kind])
    by_terminal = {d["terminal_no"]: d for d in targets}
    body = {"ids": tids, "pageNumber": page_no, "pageSize": size, "queryParams": list(by_terminal), "queryType": 1,
            "startTime": vendor_from, "endTime": vendor_to}
    body = {k: v for k, v in body.items() if v is not None}
    result = VendorResult.not_linked() if not tids else endpoint(tenant_id, body)
    vt_total = result.total or 0

    def persist(data):
        created: list = []
        with db.transaction() as c:
            by_label = _routine_types_by_label(c) if kind == ROUTINE else None
            out = [store_adas(c, tenant_id, a, by_terminal, created) if kind == AI
                   else store_routine(c, tenant_id, a, by_terminal, by_label, created) for a in data]
            notify_new(c, tenant_id, kind, created)
        return out

    def map_only(data):
        vt = _vt()
        return [_adas_dto(None, a, by_terminal.get(a.get("deviceId")), vt) if kind == AI else
                _routine_dto(None, a, by_terminal.get(a.get("deviceId")), None, vt) for a in data]

    def local():
        items, total = _local_search(tenant_id, kind, frm, to, type_ids, device_ids, by_terminal, page_no, size)
        return Local((items, total), not items, None)
    s = first.read(result, lambda d: len(d) == 0, lambda d: (persist(d), max(vt_total, len(d))),
                   lambda d: (map_only(d), max(vt_total, len(d))), local)
    items, total = s.data
    return first.Sourced(items, total, s.info)


def _check_range(frm: dt.datetime, to: dt.datetime):
    if not frm < to:
        raise ApiException(ErrorCode.INVALID_VALUE, "from must be before to")
    if frm + MAX_RANGE < to:
        raise ApiException(ErrorCode.INVALID_VALUE, "The time range may not exceed 31 days")


def _range_endpoint(kind, frm, to, tenant_id, type_ids, device_ids, page_no, size):
    _check_range(frm, to)
    vt = _vt()
    ep = bsj.adas_alarms if kind == AI else bsj.alarm_info
    return _run(tenant_id, kind, frm, to, type_ids, device_ids, page_no, size, ep, vt.format(frm), vt.format(to))


@router.get("/ai")
def ai(frm: dt.datetime = Query(..., alias="from"), to: dt.datetime = Query(...),
       alarmTypeIds: list[int] | None = Query(None), deviceIds: list[int] | None = Query(None),
       pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
       me: AuthPrincipal = Depends(require("alarm.read"))):
    s = _range_endpoint(AI, times.as_utc(frm), times.as_utc(to), me.tenant_id, alarmTypeIds, deviceIds, pageNumber, pageSize)
    return envelope.sourced(s.data, s.total, s.info)


@router.get("/routine")
def routine(frm: dt.datetime = Query(..., alias="from"), to: dt.datetime = Query(...),
            alarmTypeIds: list[int] | None = Query(None), deviceIds: list[int] | None = Query(None),
            pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
            me: AuthPrincipal = Depends(require("alarm.read"))):
    s = _range_endpoint(ROUTINE, times.as_utc(frm), times.as_utc(to), me.tenant_id, alarmTypeIds, deviceIds,
                        pageNumber, pageSize)
    return envelope.sourced(s.data, s.total, s.info)


@router.get("/routine/recent")
def recent(alarmTypeIds: list[int] | None = Query(None), deviceIds: list[int] | None = Query(None),
           pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
           me: AuthPrincipal = Depends(require("alarm.read"))):
    to = times.now()
    s = _run(me.tenant_id, ROUTINE, to - dt.timedelta(hours=24), to, alarmTypeIds, deviceIds, pageNumber, pageSize,
             bsj.recent_alarms, None, None)
    return envelope.sourced(s.data, s.total, s.info)


def poll_search(tenant_id: int, kind: str, frm: dt.datetime, to: dt.datetime, device_ids: list[int], page_no: int, size: int):
    """Poller entry: same vendor-first search (stores every page); returns the Sourced result."""
    return _range_endpoint(kind, frm, to, tenant_id, None, device_ids, page_no, size)
