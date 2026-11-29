"""Builds trips from the vendor track (port of TripBuilder): motion segments with a 5-min stop gap, >= 0.2 km."""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from .. import db
from ..common import times
from ..config import get_settings
from ..vendor.first import DataSourceInfo  # noqa: F401
from ..vendor.times import VendorTimes
from . import alerts as _alerts  # noqa: F401  (PASSENGER_COUNT_MISMATCH constant below mirrors AlertSql)
from . import track as track_mod

MOVING_KMH = 5.0
STOP_GAP = dt.timedelta(minutes=5)
MIN_STOP = dt.timedelta(minutes=1)
MIN_TRIP_KM = 0.2
MAX_STEP_KMH = 250.0
PASSENGER_COUNT_MISMATCH = 100001


@dataclass
class Point:
    time: dt.datetime
    lat: float
    lon: float
    speed: float

    @property
    def moving(self) -> bool:
        return self.speed >= MOVING_KMH


@dataclass
class Segment:
    start: dt.datetime
    end: dt.datetime | None
    first: Point
    last: Point
    distance_km: Decimal
    driving_seconds: int
    idle_seconds: int
    max_speed: float
    avg_speed: float | None
    stop_count: int


def haversine_km(a: Point, b: Point) -> float:
    d_lat, d_lon = math.radians(b.lat - a.lat), math.radians(b.lon - a.lon)
    h = math.sin(d_lat / 2) ** 2 + math.cos(math.radians(a.lat)) * math.cos(math.radians(b.lat)) * math.sin(d_lon / 2) ** 2
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(h)))


def points_from_track(track_points: list[dict]) -> list[Point]:
    out = [Point(times.parse_instant(p["deviceTime"]), p["lat"], p["lon"], float(p["speedKmh"] or 0))
           for p in track_points if p.get("deviceTime") and p.get("lat") is not None and p.get("lon") is not None]
    return sorted(out, key=lambda p: p.time)


def segments(points: list[Point], until: dt.datetime) -> list[Segment]:
    out: list[Segment] = []
    current: list[Point] = []
    last_moving = -1
    for p in points:
        if current:
            prev = current[-1]
            ended = (p.time - prev.time >= STOP_GAP) or (p.time - current[last_moving].time >= STOP_GAP)
            if ended:
                _add(out, current[:last_moving + 1], True)
                current, last_moving = [], -1
        if not current and not p.moving:
            continue
        current.append(p)
        if p.moving:
            last_moving = len(current) - 1
    if current:
        closed = until - current[last_moving].time >= STOP_GAP
        _add(out, current[:last_moving + 1], closed)
    return out


def _add(out: list[Segment], trip: list[Point], closed: bool) -> None:
    km, driving, idle, stops, max_speed = 0.0, 0, 0, 0, 0.0
    still_since: dt.datetime | None = None
    for i, p in enumerate(trip):
        max_speed = max(max_speed, p.speed)
        if i > 0:
            a = trip[i - 1]
            seconds = int((p.time - a.time).total_seconds())
            step = haversine_km(a, p)
            if seconds > 0 and step / seconds * 3600 <= MAX_STEP_KMH:
                km += step
            if a.moving or p.moving:
                driving += seconds
            else:
                idle += seconds
        if not p.moving and still_since is None:
            still_since = trip[i - 1].time if i > 0 else p.time
        elif p.moving and still_since is not None:
            if p.time - still_since >= MIN_STOP:
                stops += 1
            still_since = None
    if km < MIN_TRIP_KM:
        return
    first, last = trip[0], trip[-1]
    out.append(Segment(first.time, last.time if closed else None, first, last,
                       Decimal(str(km)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP), driving, idle, max_speed,
                       None if driving == 0 else km / driving * 3600, stops))


_ALARM_COUNT = ("(SELECT CASE WHEN COUNT(*) > 32767 THEN 32767 ELSE COUNT(*) END FROM dbo.alarms "
                "WHERE (:t = 0 OR tenant_id = :t) AND device_id = :dev AND alarm_time >= :start "
                f"AND alarm_time <= COALESCE(:end, :now) AND alarm_type_id NOT IN ({PASSENGER_COUNT_MISMATCH}))")


def _save(conn, tenant_id: int, device_id: int, s: Segment, now: dt.datetime) -> int:
    p = {"t": tenant_id, "dev": device_id, "start": times.to_db(s.start), "end": None if s.end is None else times.to_db(s.end),
         "now": times.to_db(now), "slat": s.first.lat, "slon": s.first.lon, "elat": s.last.lat, "elon": s.last.lon,
         "dist": s.distance_km, "drv": s.driving_seconds, "idle": s.idle_seconds, "mx": s.max_speed, "av": s.avg_speed,
         "stops": s.stop_count}
    n = db.execute(conn, "UPDATE dbo.trips SET end_time = :end, end_lat = :elat, end_lon = :elon, distance_km = :dist, "
                         "driving_seconds = :drv, idle_seconds = :idle, max_speed_kmh = :mx, avg_speed_kmh = :av, "
                         f"stop_count = :stops, alarm_count = {_ALARM_COUNT} "
                         "WHERE (:t = 0 OR tenant_id = :t) AND device_id = :dev AND start_time = :start AND end_time IS NULL", **p)
    if n > 0:
        return n
    hint = " WITH (UPDLOCK, HOLDLOCK)" if conn.dialect.name == "mssql" else ""
    top = "SELECT TOP (1) driver_id" if conn.dialect.name == "mssql" else "SELECT driver_id"
    lim = "" if conn.dialect.name == "mssql" else " LIMIT 1"
    return db.execute(
        conn, "INSERT INTO dbo.trips (tenant_id, device_id, driver_id, start_time, end_time, start_lat, start_lon, end_lat, "
              "end_lon, distance_km, driving_seconds, idle_seconds, max_speed_kmh, avg_speed_kmh, stop_count, alarm_count, "
              f"created_at) SELECT :t, :dev, ({top} FROM dbo.device_driver_assignments WHERE (:t = 0 OR tenant_id = :t) "
              "AND device_id = :dev AND assigned_from <= :start AND (assigned_to IS NULL OR assigned_to > :start) "
              f"ORDER BY assigned_from DESC{lim}), :start, :end, :slat, :slon, :elat, :elon, :dist, :drv, :idle, :mx, :av, "
              f":stops, {_ALARM_COUNT}, :now WHERE NOT EXISTS (SELECT 1 FROM dbo.trips{hint} WHERE (:t = 0 OR tenant_id = :t) "
              "AND device_id = :dev AND start_time < COALESCE(:end, :now) AND COALESCE(end_time, :now) > :start)", **p)


def _from(conn, tenant_id: int, device_id: int, floor: dt.datetime, now: dt.datetime) -> dt.datetime:
    top = "TOP (1) " if conn.dialect.name == "mssql" else ""
    lim = "" if top else " LIMIT 1"
    latest = db.one(conn, f"SELECT {top}start_time, end_time FROM dbo.trips WHERE (:t = 0 OR tenant_id = :t) "
                          f"AND device_id = :d ORDER BY start_time DESC{lim}", t=tenant_id, d=device_id)
    frm = floor
    if latest:
        start, end = times.as_utc(latest["start_time"]), times.as_utc(latest["end_time"])
        frm = start if end is None else max(end + dt.timedelta(seconds=1), floor)
    return max(frm, now - dt.timedelta(days=get_settings().vendor_max_track_range_days))


def build(tenant_id: int, device: dict, floor: dt.datetime) -> int:
    """Continue one device's trips from its latest trip; returns rows written (0 unless the vendor answered)."""
    now = times.now()
    with db.read_only() as c:
        frm = _from(c, tenant_id, device["id"], floor, now)
    if not frm + MIN_STOP < now:
        return 0
    res = track_mod.fetch_track(tenant_id, device, frm, now, False, 0, "LOCATED")
    if res.info.source != "VENDOR" or not res.data["points"]:
        return 0
    segs = segments(points_from_track(res.data["points"]), now)
    n = 0
    with db.transaction() as c:
        for s in segs:
            n += _save(c, tenant_id, device["id"], s, now)
    return n
