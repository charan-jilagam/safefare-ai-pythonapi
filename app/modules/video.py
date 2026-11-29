"""Video: recordings (4.1), calendar (4.6), export jobs (4.4/4.5), web-SDK token and embed info."""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import db
from ..common import audit, envelope, paging, times
from ..common.errors import ApiException, ErrorCode
from ..config import get_settings
from ..security.deps import require
from ..security.principal import AuthPrincipal
from ..vendor import credentials, errors, first
from ..vendor.api import bsj
from ..vendor.errors import require_write_success
from ..vendor.first import DataSourceInfo, Local, Sourced
from ..vendor.status import VendorResult
from ..vendor.times import VendorTimes

router = APIRouter(prefix="/api/v1", tags=["video"])
TOKEN_TTL = dt.timedelta(seconds=300)
EXPORT_COLUMNS = ("SELECT id, tenant_id, device_id, requested_by, channel, start_time, end_time, data_type, stream_type, vendor_uuid, "
                  "status, vendor_status, vendor_url, error, created_at, ready_at, checked_at FROM dbo.video_export_jobs")


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


def _vt() -> VendorTimes:
    return VendorTimes(get_settings().vendor_time_zone)


def _device(conn, tenant_id: int, dev: int) -> dict:
    d = db.one(conn, "SELECT id, tenant_id, name, terminal_no, vendor_vehicle_id, camera_count FROM dbo.devices "
                     "WHERE (:t = 0 OR tenant_id = :t) AND id = :i AND deleted_at IS NULL", t=tenant_id, i=dev)
    if not d:
        raise ApiException.not_found("Device")
    return d


def _check_range(frm, to):
    s = get_settings()
    if not frm < to:
        raise ApiException(ErrorCode.INVALID_VALUE, "from must be before to")
    if frm + dt.timedelta(days=s.vendor_max_track_range_days) < to:
        raise ApiException(ErrorCode.INVALID_VALUE, f"The time range may not exceed {s.vendor_max_track_range_days} days")


def _rec_dto(r: dict) -> dict:
    return {"id": r.get("id"), "deviceId": r["deviceId"], "channel": r["channel"], "beginTime": _f(r["begin"]),
            "endTime": _f(r["end"]), "dataType": r["dataType"], "streamType": r["streamType"], "fileSizeMb": r["size"]}


def _vendor_rec(vt: VendorTimes, dev: int, f: dict) -> dict | None:
    b, e = vt.parse(f.get("begintime")), vt.parse(f.get("endtime"))
    if f.get("channel") is None or b is None or e is None or e < b:
        return None
    size = f.get("fireSize", f.get("fileSzie", f.get("fileSize")))
    return {"id": None, "deviceId": dev, "channel": int(f["channel"]), "begin": b, "end": e,
            "dataType": int(f.get("datatype") or 0), "streamType": int(f.get("codetype") or 1),
            "size": None if size is None else Decimal(str(size))}


def _stored_files(conn, tenant_id, dev, channel, frm, to) -> list[dict]:
    return [{"id": r["id"], "deviceId": r["device_id"], "channel": r["channel"], "begin": r["begin_time"],
             "end": r["end_time"], "dataType": r["data_type"], "streamType": r["stream_type"],
             "size": None if r["file_size_mb"] is None else Decimal(str(r["file_size_mb"]))}
            for r in db.rows(conn, "SELECT id, device_id, channel, begin_time, end_time, data_type, stream_type, file_size_mb "
                                   "FROM dbo.device_video_files WHERE (:t = 0 OR tenant_id = :t) AND device_id = :d "
                                   "AND (:ch IS NULL OR channel = :ch) AND begin_time < :to AND end_time > :f "
                                   "ORDER BY begin_time, channel", t=tenant_id, d=dev, ch=channel,
                                   f=times.to_db(frm), to=times.to_db(to))]


@router.get("/devices/{dev}/recordings")
def recordings(dev: int, frm: dt.datetime = Query(..., alias="from"), to: dt.datetime = Query(...),
               channel: int | None = Query(None, ge=1, le=16), me: AuthPrincipal = Depends(require("video.playback"))):
    frm, to = times.as_utc(frm), times.as_utc(to)
    _check_range(frm, to)
    with db.read_only() as c:
        d = _device(c, me.tenant_id, dev)
    t, vt = d["tenant_id"], _vt()
    result = (VendorResult.not_linked() if d["vendor_vehicle_id"] is None else bsj.record_query(t, {
        "startTime": vt.format(frm), "endTime": vt.format(to), "queryType": 1, "queryParam": d["terminal_no"],
        "channelNo": channel or 0}))

    def persist(data):
        out = []
        with db.transaction() as c:
            for f in data.get("listFile") or []:
                r = _vendor_rec(vt, dev, f)
                if not r:
                    continue
                if db.one(c, "SELECT id FROM dbo.device_video_files WHERE device_id = :d AND channel = :ch AND begin_time = :b "
                             "AND end_time = :e AND data_type = :dt AND stream_type = :st", d=dev, ch=r["channel"],
                          b=times.to_db(r["begin"]), e=times.to_db(r["end"]), dt=r["dataType"], st=r["streamType"]):
                    db.execute(c, "UPDATE dbo.device_video_files SET file_size_mb = COALESCE(:s, file_size_mb), synced_at = :n "
                                  "WHERE device_id = :d AND channel = :ch AND begin_time = :b AND end_time = :e "
                                  "AND data_type = :dt AND stream_type = :st", s=r["size"], n=times.to_db(times.now()), d=dev,
                               ch=r["channel"], b=times.to_db(r["begin"]), e=times.to_db(r["end"]), dt=r["dataType"],
                               st=r["streamType"])
                else:
                    db.execute(c, "INSERT INTO dbo.device_video_files (tenant_id, device_id, channel, begin_time, end_time, "
                                  "data_type, stream_type, file_size_mb, synced_at) VALUES (:t, :d, :ch, :b, :e, :dt, :st, :s, :n)",
                               t=t, d=dev, ch=r["channel"], b=times.to_db(r["begin"]), e=times.to_db(r["end"]),
                               dt=r["dataType"], st=r["streamType"], s=r["size"], n=times.to_db(times.now()))
                out.append(_rec_dto(r))
        return out

    def local():
        with db.read_only() as c:
            rows = [_rec_dto(r) for r in _stored_files(c, t, dev, channel, frm, to)]
        return Local(rows, not rows, None)
    def map_only(r):
        return [_rec_dto(x) for x in (_vendor_rec(vt, dev, f) for f in r["listFile"]) if x]
    s = first.read(result, lambda r: not r.get("listFile"), persist, map_only, local)
    return envelope.sourced(s.data, s.total, s.info)


def days_of(value) -> list[int]:
    days = set()
    for part in (str(value).split(",") if value else []):
        p = part.strip()
        if re.fullmatch(r"\d{1,2}", p) and 1 <= int(p) <= 31:
            days.add(int(p))
    return sorted(days)


@router.get("/devices/{dev}/recording-calendar")
def calendar(dev: int, month: str = Query(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
             me: AuthPrincipal = Depends(require("video.playback"))):
    with db.read_only() as c:
        d = _device(c, me.tenant_id, dev)
    t = d["tenant_id"]
    result = (VendorResult.not_linked() if d["vendor_vehicle_id"] is None
              else bsj.monthly_calendar(t, d["terminal_no"], month))
    if result.is_success:
        days = days_of(result.data)
        return envelope.sourced(days, None, DataSourceInfo.vendor_empty() if not days else DataSourceInfo.vendor(False))
    if not result.status.fallback_allowed:
        raise errors.for_read(result)
    vt = _vt()
    y, m = int(month[:4]), int(month[5:])
    start = dt.datetime(y, m, 1, tzinfo=vt.zone)
    end = dt.datetime(y + (m == 12), 1 if m == 12 else m + 1, 1, tzinfo=vt.zone)
    with db.read_only() as c:
        files = _stored_files(c, t, dev, None, times.as_utc(start), times.as_utc(end))
    days = sorted({times.as_utc(f["begin"]).astimezone(vt.zone).day for f in files})
    return envelope.sourced(days, None, DataSourceInfo.local(result.status.fallback_reason, None))


# ---- exports ------------------------------------------------------------------------------------------------
def _export_dto(r: dict) -> dict:
    return {"id": r["id"], "deviceId": r["device_id"], "channel": r["channel"], "startTime": _f(r["start_time"]),
            "endTime": _f(r["end_time"]), "dataType": r["data_type"], "streamType": r["stream_type"],
            "status": r["status"], "vendorStatus": r["vendor_status"], "url": r["vendor_url"], "error": r["error"],
            "createdAt": _f(r["created_at"]), "readyAt": _f(r["ready_at"]), "checkedAt": _f(r["checked_at"])}


class ExportRequest(BaseModel):
    deviceId: int
    channel: int = Field(ge=1, le=16)
    from_: dt.datetime = Field(alias="from")
    to: dt.datetime
    dataType: int | None = Field(None, ge=0, le=2)
    streamType: int | None = Field(None, ge=1, le=2)

    model_config = {"populate_by_name": True}


def _update_export(conn, tenant_id, jid, status, vendor_status, url, error):
    now = times.to_db(times.now())
    db.execute(conn, "UPDATE dbo.video_export_jobs SET status = :s, vendor_status = :vs, "
                     "vendor_url = COALESCE(:u, vendor_url), error = :e, checked_at = :n, "
                     "ready_at = CASE WHEN :s = 'READY' AND ready_at IS NULL THEN :n ELSE ready_at END "
                     "WHERE (:t = 0 OR tenant_id = :t) AND id = :i", s=status, vs=vendor_status,
               u=None if url is None or len(url) > 1000 else url, e=error, n=now, t=tenant_id, i=jid)


def export_status(tenant_id: int, jid: int) -> Sourced:
    """Shared by GET /video/exports/{id} and the export poller."""
    with db.read_only() as c:
        job = db.one(c, EXPORT_COLUMNS + " WHERE (:t = 0 OR tenant_id = :t) AND id = :i", t=tenant_id, i=jid)
    if not job:
        raise ApiException.not_found("Video export")
    tid = job["tenant_id"]
    if job["vendor_uuid"] is None or job["status"] not in ("UPLOADING", "REQUESTED"):
        return Sourced(_export_dto(job), None, DataSourceInfo.local(None, job["checked_at"]))
    result = bsj.upload_result(tid, job["vendor_uuid"])

    def persist(r):
        st = r.get("status")
        with db.transaction() as c:
            if st == 0:
                _update_export(c, tid, jid, "READY", 0, r.get("url"), None)
            elif st == 1:
                _update_export(c, tid, jid, "FAILED", 1, None, "Upload failed")
            elif st == 3:
                _update_export(c, tid, jid, "FAILED", 3, None, "No upload record found")
            else:
                _update_export(c, tid, jid, "UPLOADING", st, None, None)
            return _export_dto(db.one(c, EXPORT_COLUMNS + " WHERE id = :i", i=jid))
    return first.read(result, lambda r: r.get("status") is None, persist, lambda r: _export_dto(job),
                      lambda: Local(_export_dto(job), False, job["checked_at"]))


@router.post("/video/exports")
def request_export(body: ExportRequest, me: AuthPrincipal = Depends(require("video.playback"))):
    t = me.require_tenant()
    frm, to = times.as_utc(body.from_), times.as_utc(body.to)
    _check_range(frm, to)
    with db.read_only() as c:
        d = _device(c, t, body.deviceId)
    if d["vendor_vehicle_id"] is None:
        raise errors.for_write(VendorResult.not_linked())
    vt = _vt()
    data_type, stream = body.dataType or 0, body.streamType or 1
    ticket = require_write_success(bsj.ftp_upload(t, {
        "startTime": vt.format(frm), "endTime": vt.format(to), "queryType": 1, "queryParam": d["terminal_no"],
        "channel": body.channel, "datatype": data_type, "codetype": stream}))
    uuid = (ticket or {}).get("uuid") if isinstance(ticket, dict) else None
    if not uuid or not str(uuid).strip() or len(str(uuid)) > 64:
        raise ApiException(ErrorCode.VENDOR_RESPONSE_INVALID)
    with db.transaction() as c:
        jid = db.insert_returning_id(c, "video_export_jobs", {
            "tenant_id": t, "device_id": d["id"], "requested_by": me.user_id, "channel": body.channel,
            "start_time": times.to_db(frm), "end_time": times.to_db(to), "data_type": data_type, "stream_type": stream,
            "vendor_uuid": str(uuid), "status": "UPLOADING", "created_at": times.to_db(times.now())})
        audit.record(c, t, me.user_id, "VIDEO_EXPORT_REQUEST", "VIDEO_EXPORT", jid, None,
                     {"deviceId": d["id"], "channel": body.channel})
        return envelope.created(_export_dto(db.one(c, EXPORT_COLUMNS + " WHERE id = :i", i=jid)))


@router.get("/video/exports")
def exports(deviceId: int | None = None, pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
            me: AuthPrincipal = Depends(require("video.playback"))):
    where = " WHERE (:t = 0 OR tenant_id = :t) AND (:d IS NULL OR device_id = :d)"
    with db.read_only() as c:
        total = int(db.scalar(c, "SELECT COUNT(*) FROM dbo.video_export_jobs" + where, t=me.tenant_id, d=deviceId) or 0)
        rows = db.rows(c, EXPORT_COLUMNS + where + " " + db.page_clause(
            c.dialect.name, "created_at DESC, id DESC", paging.offset(pageNumber, pageSize), pageSize),
            t=me.tenant_id, d=deviceId)
    return envelope.page([_export_dto(r) for r in rows], total)


@router.get("/video/exports/{jid}")
def export(jid: int, me: AuthPrincipal = Depends(require("video.playback"))):
    s = export_status(me.tenant_id, jid)
    return envelope.sourced(s.data, s.total, s.info)


# ---- SDK token / embed -------------------------------------------------------------------------------------------
def _sdk_token(tenant_id: int) -> dict:
    t = require_write_success(bsj.av_sdk_token(tenant_id))
    if not isinstance(t, dict) or not t.get("tempTk"):
        raise ApiException(ErrorCode.VENDOR_RESPONSE_INVALID)
    created = _vt().parse(t.get("createTime"))
    base = created or times.now()
    return {"token": t["tempTk"], "createdAt": _f(created), "expiresAt": _f(base + TOKEN_TTL)}


@router.get("/video/sdk-token")
def sdk_token(me: AuthPrincipal = Depends(require("video.live", "video.playback"))):
    return envelope.ok(_sdk_token(me.require_tenant()))


@router.get("/video/embed")
def embed(deviceId: int | None = None, me: AuthPrincipal = Depends(require("video.live", "video.playback"))):
    t = me.require_tenant()
    d = None
    if deviceId is not None:
        with db.read_only() as c:
            d = _device(c, t, deviceId)
    cred = credentials.resolve(t)
    if cred is None:
        raise ApiException(ErrorCode.VENDOR_NOT_CONFIGURED)
    host = re.sub(r"/api$", "", re.sub(r"/+$", "", cred.base_url))
    return envelope.ok({"demoUrl": host + "/#/videoapi/demo", "docUrl": host + "/#/videoapi/demo/doc",
                        "token": _sdk_token(t), "deviceId": d and d["id"], "terminalNo": d and d["terminal_no"],
                        "cameraCount": d and d["camera_count"]})
