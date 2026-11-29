"""Track playback (BSJ 3.2): GET /api/v1/devices/{id}/track, vendor-first, points stored for local fallback."""
from __future__ import annotations

import datetime as dt
import json
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends, Query

from .. import db
from ..common import envelope, times
from ..common.errors import ApiException, ErrorCode
from ..config import get_settings
from ..security.deps import require
from ..security.principal import AuthPrincipal
from ..vendor import first
from ..vendor.api import bsj
from ..vendor.first import Local
from ..vendor.status import VendorResult
from ..vendor.times import VendorTimes
from . import devices_repo, telemetry
from .monitor import battery, valid_coordinates

router = APIRouter(prefix="/api/v1", tags=["track"])
MAX_LOCAL_POINTS = 50_000
FILTERS = {"LOCATED": 0, "ALL": 1, "UNLOCATED": 2}


def _mileage(km):
    return None if km is None else float(Decimal(str(km)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


def _int(v):
    return None if v is None else int(v)


def _vendor_points(vt: VendorTimes, t: dict) -> list[dict]:
    out = []
    for p in t.get("trackList") or []:
        out.append({"deviceTime": _f(times.millis(vt.parse(p.get("devTime")))), "lat": p.get("lat"), "lon": p.get("lon"),
                    "speedKmh": p.get("speed"), "directionDeg": _int(p.get("direct")), "mileageKm": _mileage(p.get("mileage")),
                    "runState": _int(p.get("runState")), "positionState": _int(p.get("positionState")),
                    "batteryPct": battery(p.get("power")), "stopSeconds": _int(p.get("stopTime")),
                    "pointType": _int(p.get("pointType")),
                    "alarm": p.get("typeAlarm") if (p.get("typeAlarm") or "").strip() else None})
    return out


def _vendor_track(vt, device, frm, to, t) -> dict:
    pts = _vendor_points(vt, t)
    return {"deviceId": device["id"], "name": device["name"], "terminalNo": device["terminal_no"], "from": _f(frm),
            "to": _f(to), "pointCount": len(pts), "firstTime": _f(vt.parse(t.get("firstTime"))),
            "lastTime": _f(vt.parse(t.get("lastTime"))), "relativeMileageKm": t.get("relativeMileage"), "points": pts}


def _row(tenant_id: int, device_id: int, vt: VendorTimes, p: dict):
    time_ = times.millis(vt.parse(p.get("devTime")))
    if time_ is None or not valid_coordinates(p.get("lat"), p.get("lon")) or p.get("positionState") == 0:
        return None
    extra = {k: p.get(k) for k in ("pointType", "stopTime", "timeSecond", "typeAlarm", "alarmLevelInt", "accState")}
    return {"tenant_id": tenant_id, "device_id": device_id, "device_time": time_, "lat": p["lat"], "lon": p["lon"],
            "speed_kmh": p.get("speed"), "direction_deg": _int(p.get("direct")), "altitude_m": None,
            "mileage_km": _mileage(p.get("mileage")), "run_state": _int(p.get("runState")),
            "position_state": _int(p.get("positionState")), "battery_pct": battery(p.get("power")),
            "is_backfill": p.get("returnPass") == 1, "extra": json.dumps(extra)}


@router.get("/devices/{did}/track")
def track(did: int, frm: dt.datetime = Query(..., alias="from"), to: dt.datetime = Query(...),
          includeStops: bool = True, minStopMinutes: int = Query(0, ge=0, le=1440),
          positionFilter: str = "LOCATED", me: AuthPrincipal = Depends(require("track.read"))):
    t = me.tenant_id
    with db.read_only() as c:
        device = devices_repo.require(c, t, did)
    res = fetch_track(t, device, frm, to, includeStops, minStopMinutes, positionFilter)
    return envelope.sourced(res.data, res.total, res.info)


def fetch_track(t: int, device: dict, frm, to, include_stops: bool, min_stop_minutes: int, position_filter: str):
    """Vendor-first track for one device (shared with the trip builder). Returns first.Sourced."""
    includeStops, minStopMinutes, positionFilter = include_stops, min_stop_minutes, position_filter
    if positionFilter not in FILTERS:
        raise ApiException(ErrorCode.INVALID_VALUE, "positionFilter must be LOCATED, ALL or UNLOCATED")
    frm, to = times.as_utc(frm), times.as_utc(to)
    s = get_settings()
    if not frm < to:
        raise ApiException(ErrorCode.INVALID_VALUE, "from must be before to")
    if frm + dt.timedelta(days=s.vendor_max_track_range_days) < to:
        raise ApiException(ErrorCode.INVALID_VALUE,
                           f"The time range may not exceed {s.vendor_max_track_range_days} days")
    vt = VendorTimes(s.vendor_time_zone)
    result = (VendorResult.not_linked() if device.get("vendor_vehicle_id") is None else
              bsj.track(t, vt.format(frm), vt.format(to), 1, device["terminal_no"], minStopMinutes,
                        1 if includeStops else 0, FILTERS[positionFilter]))

    def persist(data):
        rows = [r for r in (_row(device["tenant_id"], device["id"], vt, p) for p in data.get("trackList") or []) if r]
        with db.transaction() as c:
            for r in rows:
                telemetry.insert_position(c, r)
        return _vendor_track(vt, device, frm, to, data)

    def local():
        pts: list[dict] = []
        if positionFilter != "UNLOCATED":
            with db.read_only() as c:
                rows = telemetry.positions(c, t, device["id"], frm, to, MAX_LOCAL_POINTS)
            pts = [{"deviceTime": _f(r["device_time"]), "lat": r["lat"], "lon": r["lon"], "speedKmh": r["speed_kmh"],
                    "directionDeg": r["direction_deg"], "mileageKm": None if r["mileage_km"] is None else float(r["mileage_km"]),
                    "runState": r["run_state"], "positionState": r["position_state"], "batteryPct": r["battery_pct"],
                    "stopSeconds": None, "pointType": None, "alarm": None} for r in rows]
        dto = {"deviceId": device["id"], "name": device["name"], "terminalNo": device["terminal_no"], "from": _f(frm),
               "to": _f(to), "pointCount": len(pts), "firstTime": pts[0]["deviceTime"] if pts else None,
               "lastTime": pts[-1]["deviceTime"] if pts else None, "relativeMileageKm": None, "points": pts}
        return Local(dto, not pts, None)
    res = first.read(result, lambda d: not d.get("trackList"), persist, lambda d: _vendor_track(vt, device, frm, to, d), local)
    return res
