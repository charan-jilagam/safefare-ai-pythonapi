"""Trips: list/summary/detail/route + manual create/update/delete (trips built from positions come from the builder)."""
from __future__ import annotations

import datetime as dt
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import db
from ..common import audit, envelope, paging, ranges, times
from ..common.errors import ApiException, ErrorCode
from ..security.deps import require
from ..security.principal import AuthPrincipal
from . import alerts, telemetry

router = APIRouter(prefix="/api/v1/trips", tags=["trips"])
DEFAULT_RANGE, MAX_RANGE = dt.timedelta(days=7), dt.timedelta(days=92)
MAX_ROUTE_POINTS = 5000

SELECT = ("SELECT tr.id, tr.tenant_id, tr.device_id, d.name AS device_name, d.terminal_no, tr.driver_id, r.name AS driver_name, "
          "tr.start_time, tr.end_time, tr.start_lat, tr.start_lon, tr.end_lat, tr.end_lon, tr.distance_km, "
          "tr.driving_seconds, tr.idle_seconds, tr.max_speed_kmh, tr.avg_speed_kmh, tr.stop_count, tr.alarm_count "
          "FROM dbo.trips tr JOIN dbo.devices d ON d.id = tr.device_id LEFT JOIN dbo.drivers r ON r.id = tr.driver_id")
FILTER = (" WHERE (:t = 0 OR tr.tenant_id = :t) AND tr.start_time >= :f AND tr.start_time < :to "
          "AND (:dev IS NULL OR tr.device_id = :dev) AND (:drv IS NULL OR tr.driver_id = :drv)")


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


def _dec(v) -> float:
    return float(Decimal(str(v or 0)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))


def trip_dto(r: dict) -> dict:
    start, end = times.as_utc(r["start_time"]), times.as_utc(r["end_time"])
    duration = int(((end or times.now()) - start).total_seconds())
    return {"id": r["id"], "deviceId": r["device_id"], "deviceName": r["device_name"], "terminalNo": r["terminal_no"],
            "driverId": r["driver_id"], "driverName": r["driver_name"], "startTime": _f(start), "endTime": _f(end),
            "inProgress": end is None, "startLat": r["start_lat"], "startLon": r["start_lon"], "endLat": r["end_lat"],
            "endLon": r["end_lon"], "distanceKm": _dec(r["distance_km"]), "durationSeconds": duration,
            "drivingSeconds": r["driving_seconds"] or 0, "idleSeconds": r["idle_seconds"] or 0,
            "maxSpeedKmh": r["max_speed_kmh"], "avgSpeedKmh": r["avg_speed_kmh"], "stopCount": r["stop_count"] or 0,
            "alarmCount": r["alarm_count"] or 0}


def _filter(tenant_id, frm, to, device_id, driver_id):
    rng = ranges.of(frm, to, DEFAULT_RANGE, MAX_RANGE)
    return rng, {"t": tenant_id, "f": times.to_db(rng.start), "to": times.to_db(rng.end), "dev": device_id, "drv": driver_id}


def _load(conn, tenant_id: int, tid: int) -> dict:
    r = db.one(conn, SELECT + " WHERE (:t = 0 OR tr.tenant_id = :t) AND tr.id = :id", t=tenant_id, id=tid)
    if not r:
        raise ApiException.not_found("Trip")
    return r


def _stops(conn, tenant_id: int, tid: int) -> list[dict]:
    return [{"id": s["id"], "stopType": s["stop_type"], "startTime": _f(s["start_time"]), "endTime": _f(s["end_time"]),
             "lat": s["lat"], "lon": s["lon"], "address": s["address"]}
            for s in db.rows(conn, "SELECT id, stop_type, start_time, end_time, lat, lon, address FROM dbo.trip_stops "
                                   "WHERE (:t = 0 OR tenant_id = :t) AND trip_id = :id ORDER BY start_time", t=tenant_id, id=tid)]


@router.get("")
def list_trips(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
               deviceId: int | None = None, driverId: int | None = None, pageNumber: int = Query(1, ge=1),
               pageSize: int = Query(20, ge=1, le=100), me: AuthPrincipal = Depends(require("track.read"))):
    _, p = _filter(me.tenant_id, frm, to, deviceId, driverId)
    with db.read_only() as c:
        total = int(db.scalar(c, "SELECT COUNT(*) FROM dbo.trips tr" + FILTER, **p) or 0)
        rows = db.rows(c, SELECT + FILTER + " " + db.page_clause(c.dialect.name, "tr.start_time DESC, tr.id DESC",
                                                                paging.offset(pageNumber, pageSize), pageSize), **p)
    return envelope.page([trip_dto(r) for r in rows], total)


@router.get("/summary")
def summary(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
            deviceId: int | None = None, driverId: int | None = None, me: AuthPrincipal = Depends(require("track.read"))):
    rng, p = _filter(me.tenant_id, frm, to, deviceId, driverId)
    with db.read_only() as c:
        mssql = c.dialect.name == "mssql"
        dur = ("CAST(DATEDIFF(SECOND, tr.start_time, COALESCE(tr.end_time, :now)) AS bigint)" if mssql else
               "CAST((julianday(COALESCE(tr.end_time, :now)) - julianday(tr.start_time)) * 86400 AS INTEGER)")
        day = "CAST(tr.start_time AS date)" if mssql else "date(tr.start_time)"
        t = db.one(c, "SELECT COUNT(*) AS trips, COALESCE(SUM(CASE WHEN tr.end_time IS NULL THEN 1 ELSE 0 END), 0) AS open_trips, "
                      f"COALESCE(SUM(tr.distance_km), 0) AS distance, COALESCE(SUM({dur}), 0) AS duration, "
                      "COALESCE(SUM(CAST(tr.driving_seconds AS bigint)), 0) AS driving, "
                      "COALESCE(SUM(CAST(tr.idle_seconds AS bigint)), 0) AS idle, MAX(tr.max_speed_kmh) AS max_speed, "
                      "COALESCE(SUM(CAST(tr.alarm_count AS int)), 0) AS alarms FROM dbo.trips tr" + FILTER,
                   now=times.to_db(times.now()), **p)
        days = db.rows(c, f"SELECT {day} AS day, COUNT(*) AS trips, COALESCE(SUM(tr.distance_km), 0) AS distance, "
                          "COALESCE(SUM(CAST(tr.driving_seconds AS bigint)), 0) AS driving FROM dbo.trips tr" + FILTER +
                       f" GROUP BY {day} ORDER BY {day}", **p)
    count, dist, duration = int(t["trips"]), Decimal(str(t["distance"] or 0)), int(t["duration"] or 0)
    return envelope.ok({
        "from": times.format_api(rng.start), "to": times.format_api(rng.end), "tripCount": count,
        "inProgressCount": int(t["open_trips"]), "totalDistanceKm": _dec(dist), "totalDurationSeconds": duration,
        "totalDrivingSeconds": int(t["driving"]), "totalIdleSeconds": int(t["idle"]),
        "avgDistanceKm": 0.0 if count == 0 else _dec(dist / count), "avgDurationSeconds": 0 if count == 0 else duration // count,
        "maxSpeedKmh": t["max_speed"], "alarmCount": int(t["alarms"]),
        "days": [{"day": str(d["day"])[:10], "tripCount": int(d["trips"]), "distanceKm": _dec(d["distance"]),
                  "drivingSeconds": int(d["driving"])} for d in days]})


@router.get("/{tid}")
def get_trip(tid: int, me: AuthPrincipal = Depends(require("track.read"))):
    with db.read_only() as c:
        return envelope.ok({"trip": trip_dto(_load(c, me.tenant_id, tid)), "stops": _stops(c, me.tenant_id, tid)})


@router.get("/{tid}/route")
def route(tid: int, me: AuthPrincipal = Depends(require("track.read"))):
    t = me.tenant_id
    with db.read_only() as c:
        trip = trip_dto(_load(c, t, tid))
        start = times.parse_instant(trip["startTime"])
        end = times.now() if trip["endTime"] is None else times.parse_instant(trip["endTime"])
        rows = telemetry.positions(c, t, trip["deviceId"], start, end, MAX_ROUTE_POINTS + 1)
        points = [{"deviceTime": _f(r["device_time"]), "lat": r["lat"], "lon": r["lon"], "speedKmh": r["speed_kmh"],
                   "directionDeg": r["direction_deg"], "mileageKm": None if r["mileage_km"] is None else _dec(r["mileage_km"])}
                  for r in rows[:MAX_ROUTE_POINTS]]
        stops = _stops(c, t, tid)
        events = alerts.for_device(c, t, trip["deviceId"], start, end + dt.timedelta(milliseconds=1), 500)
    return envelope.ok({"trip": trip, "points": points, "truncated": len(rows) > MAX_ROUTE_POINTS, "stops": stops,
                        "events": events})


class TripRequest(BaseModel):
    deviceId: int
    driverId: int | None = None
    startTime: dt.datetime
    endTime: dt.datetime | None = None
    startLat: float | None = Field(None, ge=-90, le=90)
    startLon: float | None = Field(None, ge=-180, le=180)
    endLat: float | None = Field(None, ge=-90, le=90)
    endLon: float | None = Field(None, ge=-180, le=180)
    distanceKm: Decimal | None = Field(None, ge=0, max_digits=10, decimal_places=3)
    drivingSeconds: int | None = Field(None, ge=0)
    idleSeconds: int | None = Field(None, ge=0)
    maxSpeedKmh: float | None = Field(None, ge=0, le=500)
    avgSpeedKmh: float | None = Field(None, ge=0, le=500)


def _validate(conn, tenant_id: int, req: TripRequest) -> tuple[dt.datetime, dt.datetime | None]:
    start = times.millis(times.as_utc(req.startTime))
    end = None if req.endTime is None else times.millis(times.as_utc(req.endTime))
    if end is not None and end < start:
        raise ApiException(ErrorCode.INVALID_VALUE, "endTime must not be before startTime")
    if start > times.now():
        raise ApiException(ErrorCode.INVALID_VALUE, "startTime must not be in the future")
    if not db.one(conn, "SELECT id FROM dbo.devices WHERE (:t = 0 OR tenant_id = :t) AND id = :i AND deleted_at IS NULL",
                  t=tenant_id, i=req.deviceId):
        raise ApiException(ErrorCode.INVALID_REFERENCE, "deviceId does not exist")
    if req.driverId is not None and not db.one(
            conn, "SELECT id FROM dbo.drivers WHERE (:t = 0 OR tenant_id = :t) AND id = :i AND deleted_at IS NULL",
            t=tenant_id, i=req.driverId):
        raise ApiException(ErrorCode.INVALID_REFERENCE, "driverId does not exist")
    return start, end


def _values(req: TripRequest, start, end) -> dict:
    return {"device_id": req.deviceId, "driver_id": req.driverId, "start_time": times.to_db(start),
            "end_time": None if end is None else times.to_db(end), "start_lat": req.startLat, "start_lon": req.startLon,
            "end_lat": req.endLat, "end_lon": req.endLon, "distance_km": req.distanceKm or Decimal("0"),
            "driving_seconds": req.drivingSeconds or 0, "idle_seconds": req.idleSeconds or 0,
            "max_speed_kmh": req.maxSpeedKmh, "avg_speed_kmh": req.avgSpeedKmh}


@router.post("")
def create(req: TripRequest, me: AuthPrincipal = Depends(require("track.read", "trip.create"))):
    # Java: class-level track.read AND method-level trip.create
    if not (me.has("track.read") and me.has("trip.create")):
        raise ApiException(ErrorCode.FORBIDDEN)
    t = me.require_tenant()
    with db.transaction() as c:
        start, end = _validate(c, t, req)
        tid = db.insert_returning_id(c, "trips", {"tenant_id": t, **_values(req, start, end), "stop_count": 0,
                                                   "alarm_count": 0, "created_at": times.to_db(times.now())})
        audit.record(c, t, me.user_id, "TRIP_CREATE", "TRIP", tid, None,
                     {"deviceId": req.deviceId, "startTime": times.format_api(start)})
        return envelope.created({"trip": trip_dto(_load(c, t, tid)), "stops": _stops(c, t, tid)})


@router.put("/{tid}")
def update(tid: int, req: TripRequest, me: AuthPrincipal = Depends(require("track.read", "trip.update"))):
    if not (me.has("track.read") and me.has("trip.update")):
        raise ApiException(ErrorCode.FORBIDDEN)
    with db.transaction() as c:
        before = _load(c, me.tenant_id, tid)
        t = before["tenant_id"]
        start, end = _validate(c, t, req)
        v = _values(req, start, end)
        sets = ", ".join(f"{k} = :{k}" for k in v)
        db.execute(c, f"UPDATE dbo.trips SET {sets} WHERE id = :id", id=tid, **v)
        audit.record(c, t, me.user_id, "TRIP_UPDATE", "TRIP", tid,
                     {"deviceId": before["device_id"], "startTime": _f(before["start_time"])},
                     {"deviceId": req.deviceId, "startTime": times.format_api(start)})
        return envelope.ok({"trip": trip_dto(_load(c, t, tid)), "stops": _stops(c, t, tid)})


@router.delete("/{tid}")
def delete(tid: int, me: AuthPrincipal = Depends(require("track.read", "trip.delete"))):
    if not (me.has("track.read") and me.has("trip.delete")):
        raise ApiException(ErrorCode.FORBIDDEN)
    with db.transaction() as c:
        before = _load(c, me.tenant_id, tid)
        db.execute(c, "DELETE FROM dbo.trip_stops WHERE trip_id = :id", id=tid)
        db.execute(c, "DELETE FROM dbo.trips WHERE id = :id", id=tid)
        audit.record(c, before["tenant_id"], me.user_id, "TRIP_DELETE", "TRIP", tid,
                     {"deviceId": before["device_id"], "startTime": _f(before["start_time"])}, None)
    return envelope.ok(None)
