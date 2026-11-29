"""GET /api/v1/monitor/realtime - vendor-first live status (BSJ 3.1) stored into device_latest_state/positions."""
from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query

from .. import db
from ..common import envelope, times
from ..common.errors import ApiException, ErrorCode
from ..config import get_settings
from ..security.deps import require
from ..security.principal import AuthPrincipal
from ..vendor import first
from ..vendor.api import bsj
from ..vendor.first import DataSourceInfo, Local
from ..vendor.status import FallbackReason, VendorResult
from ..vendor.times import VendorTimes
from . import devices_repo, telemetry

router = APIRouter(prefix="/api/v1", tags=["monitor"])
ONLINE = {1, 2, 5}
MAX_ALARM = 200


def _vt() -> VendorTimes:
    return VendorTimes(get_settings().vendor_time_zone)


def valid_coordinates(lat, lon) -> bool:
    return (lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180
            and not (lat == 0 and lon == 0))


def battery(power: Any) -> int | None:
    if power is None:
        return None
    try:
        v = int(float(str(power).strip()))
    except ValueError:
        return None
    return v if 0 <= v <= 100 else None


def _num(v, cast=float):
    return None if v is None else cast(v)


def to_latest(tenant_id: int, device_id: int, v: dict) -> dict:
    """One vendor realtime vehicle (3.1 'list' item) -> device_latest_state row."""
    pos_state = v.get("posState")
    located = pos_state is not None and pos_state > 0 and valid_coordinates(v.get("lat"), v.get("lon"))
    nz = lambda x: 0 if x is None else x
    sensors = {"temperature": v.get("temperature"), "humidity": v.get("humidity"),
               "fuel": {k: nz(v.get(k)) for k in ("firstOilScale", "firstOilMete", "secondOilScale", "secondOilMete")},
               "load": {"status": nz(v.get("loadStatus")), "value": nz(v.get("loadValue")),
                        "wholeWeigh": nz(v.get("wholeWeigh")), "loadWeigh": nz(v.get("loadWeigh"))},
               "accState": v.get("accState"), "expired": v.get("expired")}
    state = v.get("vehicleState")
    alarm = v.get("alarm")
    mileage = v.get("mileage")
    return {"device_id": device_id, "tenant_id": tenant_id,
            "device_time": times.millis(_vt().parse(v.get("devTime"))),
            "lat": v["lat"] if located else None, "lon": v["lon"] if located else None,
            "speed_kmh": _num(v.get("speed")), "direction_deg": _num(v.get("direct"), int),
            "altitude_m": _num(v.get("high")),
            "mileage_km": None if mileage is None else Decimal(str(mileage)).quantize(Decimal("0.001"), ROUND_HALF_UP),
            "status_code": state if isinstance(state, int) and 0 <= state <= 5 else 3,
            "position_mode": _num(pos_state, int), "battery_pct": battery(v.get("power")),
            "gsm_signal": _num(v.get("gsmSin"), int), "network_type": _num(v.get("netModel"), int),
            "sensors": json.dumps(sensors), "active_alarm": alarm[:MAX_ALARM] if alarm else None,
            "video_capable": v.get("videoType") == 1}


def _dto_from_latest(d: dict) -> dict:
    sensors = d.get("sensors")
    try:
        sensors = json.loads(sensors) if isinstance(sensors, str) else sensors
    except ValueError:
        sensors = None
    return {"deviceId": d["id"], "vendorVehicleId": d["vendor_vehicle_id"], "name": d["name"],
            "terminalNo": d["terminal_no"], "statusCode": d["status_code"], "deviceTime": d["device_time"],
            "lat": d["lat"], "lon": d["lon"], "speedKmh": d["speed_kmh"], "directionDeg": d["direction_deg"],
            "altitudeM": d["altitude_m"], "mileageKm": d["mileage_km"], "positionMode": d["position_mode"],
            "batteryPct": d["battery_pct"], "gsmSignal": d["gsm_signal"], "networkType": d["network_type"],
            "activeAlarm": d["active_alarm"], "videoCapable": bool(d["video_capable"]), "sensors": sensors,
            "receivedAt": d["received_at"]}


def _local_state(conn, tenant_id: int, ids: list[int], online: int | None, offline: int | None) -> dict:
    maxq = get_settings().vendor_max_query_devices
    states = []
    for i in range(0, len(ids), maxq):
        states += [_dto_from_latest(r) for r in telemetry.latest(conn, tenant_id, ids[i:i + maxq])]
    on = sum(1 for s in states if s["statusCode"] in ONLINE)
    return {"onlineCount": on if online is None else online,
            "offlineCount": len(states) - on if offline is None else offline, "devices": states}


def _fetch(tenant_id: int, terminals: list[str]) -> VendorResult:
    s = get_settings()
    online = offline = 0
    allv: list[dict] = []
    for i in range(0, len(terminals), s.vendor_realtime_batch_size):
        r = bsj.realtime(tenant_id, "1", terminals[i:i + s.vendor_realtime_batch_size])
        if not r.is_success:
            return r
        if isinstance(r.data, dict):
            online += r.data.get("onlineNum") or 0
            offline += r.data.get("offlineNum") or 0
            allv += r.data.get("list") or []
    return VendorResult.success({"onlineNum": online, "offlineNum": offline, "list": allv})


def realtime(tenant_id: int, device_ids: list[int] | None):
    s = get_settings()
    with db.read_only() as conn:
        if not device_ids:
            targets = devices_repo.find_all_active(conn, tenant_id)
        else:
            uniq = list(dict.fromkeys(device_ids))
            if len(uniq) > s.vendor_max_query_devices:
                raise ApiException(ErrorCode.INVALID_VALUE, f"At most {s.vendor_max_query_devices} devices per request")
            targets = devices_repo.find_active_by_ids(conn, tenant_id, uniq)
            if len(targets) != len(uniq):
                raise ApiException.not_found("Device")
    targets = devices_repo.linked(targets)
    if not targets:
        return first.Sourced({"onlineCount": 0, "offlineCount": 0, "devices": []}, None,
                             DataSourceInfo.local(FallbackReason.NOT_LINKED_TO_VENDOR, None))
    by_terminal = {d["terminal_no"]: d for d in targets}
    ids = [d["id"] for d in targets]
    result = _fetch(tenant_id, list(by_terminal))

    def persist(info: dict):
        with db.transaction() as conn:
            for v in info["list"]:
                d = by_terminal.get(v.get("terminalNo"))
                if not d:
                    continue
                row = to_latest(tenant_id, d["id"], v)
                telemetry.upsert_latest(conn, row)
                if row["device_time"] and row["lat"] is not None and row["lon"] is not None:
                    telemetry.insert_position(conn, {
                        "tenant_id": tenant_id, "device_id": d["id"], "device_time": row["device_time"],
                        "lat": row["lat"], "lon": row["lon"], "speed_kmh": row["speed_kmh"],
                        "direction_deg": row["direction_deg"], "altitude_m": row["altitude_m"],
                        "mileage_km": row["mileage_km"], "run_state": None, "position_state": row["position_mode"],
                        "battery_pct": row["battery_pct"], "is_backfill": False, "extra": None})
            return _local_state(conn, tenant_id, ids, info.get("onlineNum"), info.get("offlineNum"))

    def map_only(info: dict):
        states = []
        for v in info["list"]:
            d = by_terminal.get(v.get("terminalNo"))
            r = to_latest(0, d["id"] if d else 0, v)
            states.append({"deviceId": d["id"] if d else None, "vendorVehicleId": v.get("vehicleId"),
                           "name": v.get("plate"), "terminalNo": v.get("terminalNo"), "statusCode": r["status_code"],
                           "deviceTime": r["device_time"], "lat": r["lat"], "lon": r["lon"], "speedKmh": r["speed_kmh"],
                           "directionDeg": r["direction_deg"], "altitudeM": r["altitude_m"], "mileageKm": r["mileage_km"],
                           "positionMode": r["position_mode"], "batteryPct": r["battery_pct"],
                           "gsmSignal": r["gsm_signal"], "networkType": r["network_type"],
                           "activeAlarm": r["active_alarm"], "videoCapable": r["video_capable"],
                           "sensors": json.loads(r["sensors"]), "receivedAt": None})
        return {"onlineCount": info.get("onlineNum") or 0, "offlineCount": info.get("offlineNum") or 0, "devices": states}

    def local():
        with db.read_only() as conn:
            st = _local_state(conn, tenant_id, ids, None, None)
        synced = max((x["receivedAt"] for x in st["devices"] if x["receivedAt"]), default=None, key=times.as_utc)
        return Local(st, not st["devices"], times.as_utc(synced) if synced else None)

    return first.read(result, lambda info: not info.get("list"), persist, map_only, local)


@router.get("/monitor/realtime")
def realtime_route(deviceIds: list[int] | None = Query(None), me: AuthPrincipal = Depends(require("device.read"))):
    sourced = realtime(me.tenant_id, deviceIds)
    return envelope.sourced(sourced.data, sourced.total, sourced.info)
