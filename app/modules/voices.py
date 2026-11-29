"""Custom voices (/api/v1/voices): vendor audio library (9.1/9.2) and the geofence voice list."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends, File, Form, UploadFile

from .. import db
from ..common import audit, envelope, times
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
from ..vendor.times import VendorTimes
from . import vendor_users

router = APIRouter(prefix="/api/v1/voices", tags=["voices"])
MAX_BYTES = 10 * 1024 * 1024
COLUMNS = ("SELECT id, vendor_voice_id, name, file_size_mb, vendor_path, ftp_base_url, vendor_user_id, import_type, "
           "vendor_created_at, synced_at FROM dbo.custom_voices")


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


def _size(mb):
    if mb is None or mb < 0 or mb >= 1_000_000:
        return None
    return float(Decimal(str(mb)).quantize(Decimal("0.01"), ROUND_HALF_UP))


def url(base, path):
    if base is None or path is None:
        return None
    if base.endswith("/") and path.startswith("/"):
        return base + path[1:]
    if not base.endswith("/") and not path.startswith("/"):
        return base + "/" + path
    return base + path


def _dto(r: dict) -> dict:
    return {"id": r["id"], "vendorVoiceId": r["vendor_voice_id"], "name": r["name"],
            "fileSizeMb": None if r["file_size_mb"] is None else float(r["file_size_mb"]), "path": r["vendor_path"],
            "url": url(r["ftp_base_url"], r["vendor_path"]), "vendorUserId": r["vendor_user_id"],
            "importType": r["import_type"], "createdAt": _f(r["vendor_created_at"]), "syncedAt": _f(r["synced_at"])}


def _trunc(s, n):
    return None if s is None else str(s)[:n]


def _upsert(conn, t: int, v: dict, vendor_user_id, vt: VendorTimes):
    now = times.to_db(times.now())
    p = dict(t=t, vid=v["id"], name=_trunc(v.get("name"), 120), size=_size(v.get("fileSize")),
             path=_trunc(v.get("path"), 500), ftp=_trunc(v.get("ftpPath"), 300),
             uid=v.get("userId") if v.get("userId") is not None else vendor_user_id, it=v.get("importType"),
             ca=times.to_db(vt.parse(v.get("createTime"))), now=now)
    if db.one(conn, "SELECT id FROM dbo.custom_voices WHERE tenant_id = :t AND vendor_voice_id = :vid", t=t, vid=v["id"]):
        db.execute(conn, "UPDATE dbo.custom_voices SET name = COALESCE(:name, name), file_size_mb = COALESCE(:size, file_size_mb), "
                         "vendor_path = COALESCE(:path, vendor_path), ftp_base_url = COALESCE(:ftp, ftp_base_url), "
                         "vendor_user_id = COALESCE(:uid, vendor_user_id), import_type = COALESCE(:it, import_type), "
                         "vendor_created_at = COALESCE(:ca, vendor_created_at), synced_at = :now, deleted_at = NULL "
                         "WHERE tenant_id = :t AND vendor_voice_id = :vid", **p)
    else:
        p["name"] = p["name"] or f"Voice {v['id']}"
        db.execute(conn, "INSERT INTO dbo.custom_voices (tenant_id, vendor_voice_id, name, file_size_mb, vendor_path, "
                         "ftp_base_url, vendor_user_id, import_type, vendor_created_at, source, synced_at) VALUES "
                         "(:t, :vid, :name, :size, :path, :ftp, :uid, :it, :ca, 'VENDOR', :now)", **p)


def _read(t: int, result, vendor_user_id, complete: bool):
    vt = VendorTimes(get_settings().vendor_time_zone)

    def stored():
        with db.read_only() as c:
            return db.rows(c, COLUMNS + " WHERE (:t = 0 OR tenant_id = :t) AND deleted_at IS NULL AND vendor_voice_id IS NOT NULL "
                                        "AND (:u IS NULL OR vendor_user_id = :u) ORDER BY name, id", t=t, u=vendor_user_id)

    def persist(data):
        seen = []
        with db.transaction() as c:
            for v in data:
                if v.get("id") is not None:
                    seen.append(v["id"])
                    _upsert(c, t, v, vendor_user_id, vt)
            if complete and vendor_user_id is not None:
                frag, p = in_clause("k", seen or [-1])
                db.execute(c, "UPDATE dbo.custom_voices SET deleted_at = :n WHERE (:t = 0 OR tenant_id = :t) AND "
                              "vendor_user_id = :u AND deleted_at IS NULL AND vendor_voice_id IS NOT NULL AND vendor_voice_id "
                              f"NOT IN ({frag})", n=times.to_db(times.now()), t=t, u=vendor_user_id, **p)
            rows = [db.one(c, COLUMNS + " WHERE (:t = 0 OR tenant_id = :t) AND vendor_voice_id = :v", t=t, v=i) for i in seen]
        return [_dto(r) for r in sorted(rows, key=lambda r: (r["name"] or "").lower())]

    def map_only(data):
        return [{"id": None, "vendorVoiceId": v.get("id"), "name": v.get("name"), "fileSizeMb": _size(v.get("fileSize")),
                 "path": v.get("path"), "url": url(v.get("ftpPath"), v.get("path")), "vendorUserId": v.get("userId"),
                 "importType": v.get("importType"), "createdAt": _f(vt.parse(v.get("createTime"))), "syncedAt": None}
                for v in data]

    def local():
        rows = [_dto(r) for r in stored()]
        return Local(rows, not rows, None)
    return first.read(result, lambda d: len(d) == 0, persist, map_only, local)


@router.get("")
def list_voices(vendorUserId: int | None = None, me: AuthPrincipal = Depends(require("voice.read"))):
    t = me.require_tenant()
    with db.transaction() as c:      # may store the key owner on first use
        vuid = vendor_users.vendor_user_id(c, t, vendorUserId)
    s = _read(t, bsj.get_voices(t, vuid), vuid, True)
    return envelope.sourced(s.data, s.total, s.info)


@router.get("/fence")
def fence_voices(me: AuthPrincipal = Depends(require("geofence.read"))):
    t = me.require_tenant()
    s = _read(t, bsj.path_voices(t), None, False)
    return envelope.sourced(s.data, s.total, s.info)


@router.post("")
def upload(name: str = Form(...), file: UploadFile = File(...), vendorUserId: int | None = Form(None),
           me: AuthPrincipal = Depends(require("voice.create"))):
    t = me.require_tenant()
    if not name.strip() or len(name) > 120:
        raise ApiException(ErrorCode.INVALID_VALUE, "name is required (at most 120 characters)")
    filename = file.filename
    content = file.file.read(MAX_BYTES + 1)
    if not content or not filename or not filename.lower().endswith(".wav"):
        raise ApiException(ErrorCode.INVALID_VALUE, "A non-empty .wav file is required")
    if len(content) > MAX_BYTES:
        raise ApiException(ErrorCode.INVALID_VALUE, "The file may not exceed 10 MB")
    with db.transaction() as c:      # may store the key owner on first use
        vuid = vendor_users.vendor_user_id(c, t, vendorUserId)
    require_write_success(bsj.add_voice(t, vuid, name.strip(), filename, content))
    with db.transaction() as c:
        audit.record(c, t, me.user_id, "VOICE_UPLOAD", "CUSTOM_VOICE", None, None,
                     {"name": name.strip(), "vendorUserId": vuid, "bytes": len(content)})
    s = _read(t, bsj.get_voices(t, vuid), vuid, True)
    return envelope.created(s.data)


def vendor_voice_id(conn, tenant_id: int, local_id: int) -> int:
    r = db.one(conn, "SELECT vendor_voice_id FROM dbo.custom_voices WHERE (:t = 0 OR tenant_id = :t) AND id = :i "
                     "AND deleted_at IS NULL", t=tenant_id, i=local_id)
    if not r:
        raise ApiException.not_found("Voice")
    if r["vendor_voice_id"] is None:
        raise ApiException(ErrorCode.INVALID_REFERENCE, "The voice is not linked to the vendor")
    return r["vendor_voice_id"]
