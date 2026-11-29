"""GPS auto start / auto complete of dispatches (port of DispatchGpsService, DepartureDetector, ArrivalDetector).

A trip is started when the vehicle leaves the origin zone (after dwelling there, with sustained movement) and completed
when it dwells inside the destination zone. Also links GPS trips (dbo.trips) to the dispatch. Run by the `dispatch_gps`
poller (`runner()` in app/polling/scheduler.py)."""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field

from .. import db
from ..common import audit, geo, times
from . import dispatch as dsp, notifications, telemetry

log = logging.getLogger(__name__)
MAX_POINTS = 50_000
LINK_PAD = dt.timedelta(minutes=2)
TRACKING_TAIL = dt.timedelta(hours=24)
MAX_STEP_KMH = 250.0


@dataclass(frozen=True)
class Props:
    default_radius_m: int = 150
    exit_hysteresis_m: int = 50
    moving_kmh: float = 5.0
    origin_min_presence: dt.timedelta = dt.timedelta(minutes=1)
    origin_lookback: dt.timedelta = dt.timedelta(hours=12)
    sustained_movement: dt.timedelta = dt.timedelta(minutes=2)
    min_departure_distance_m: int = 300
    min_path_distance_m: int = 500
    max_position_gap: dt.timedelta = dt.timedelta(minutes=3)
    early_start_tolerance: dt.timedelta = dt.timedelta(minutes=30)
    arrival_dwell: dt.timedelta = dt.timedelta(minutes=5)
    overdue_grace: dt.timedelta = dt.timedelta(hours=6)
    late_detection_grace: dt.timedelta = dt.timedelta(hours=6)
    auto_start_from: tuple = ("ASSIGNED", "ACCEPTED")
    auto_complete: bool = True
    max_dispatches_per_run: int = 500


@dataclass(frozen=True)
class Point:
    time: dt.datetime
    lat: float
    lon: float
    speed_kmh: float | None


@dataclass(frozen=True)
class Zone:
    lat: float
    lon: float
    radius_m: float
    hysteresis_m: float

    def distance_m(self, p: Point) -> float:
        return geo.metres(self.lat, self.lon, p.lat, p.lon)

    def inside(self, p: Point) -> bool:
        return self.distance_m(p) <= self.radius_m

    def outside(self, p: Point) -> bool:
        return self.distance_m(p) > self.radius_m + self.hysteresis_m


@dataclass
class Departure:
    state: str                      # PENDING | AT_ORIGIN | DEPARTED
    departed_at: dt.datetime | None = None
    last_seen: dt.datetime | None = None


@dataclass
class Arrival:
    state: str                      # NONE | ARRIVING | ARRIVED
    entered_at: dt.datetime | None = None


def _sustained(points: list[Point], start: int, origin: Zone, p: Props) -> bool:
    path_m, run_start, long_enough, far_enough = 0.0, None, False, False
    for j in range(start, len(points)):
        q = points[j]
        step_kmh = 0.0
        if j > start:
            if origin.inside(q):
                return False                      # came back before the departure was confirmed
            a = points[j - 1]
            seconds = int((q.time - a.time).total_seconds())
            step_m = geo.metres(a.lat, a.lon, q.lat, q.lon)
            if seconds > 0:
                step_kmh = step_m / seconds * 3.6
                if step_kmh <= MAX_STEP_KMH:
                    path_m += step_m
            if dt.timedelta(seconds=seconds) > p.max_position_gap:
                run_start = None                  # signal loss breaks the movement run
        moving = q.speed_kmh >= p.moving_kmh if q.speed_kmh is not None else step_kmh >= p.moving_kmh
        if moving:
            if run_start is None:
                run_start = q.time
            if q.time - run_start >= p.sustained_movement:
                long_enough = True
        else:
            run_start = None
        if origin.distance_m(q) >= p.min_departure_distance_m:
            far_enough = True
        if long_enough and far_enough and path_m >= p.min_path_distance_m:
            return True
    return False


def detect_departure(points: list[Point], origin: Zone, window_start, window_end, p: Props) -> Departure:
    presence_start = last_inside = None
    qualified = False
    for i, pt in enumerate(points):
        if origin.inside(pt):
            if presence_start is None:
                presence_start = pt.time
            last_inside = pt.time
            if last_inside - presence_start >= p.origin_min_presence:
                qualified = True
        elif origin.outside(pt):
            if qualified and window_start <= pt.time <= window_end and _sustained(points, i, origin, p):
                return Departure("DEPARTED", pt.time, last_inside)
            presence_start, qualified = None, False
    return Departure("AT_ORIGIN" if qualified else "PENDING", None, last_inside)


def detect_arrival(points: list[Point], dest: Zone, now, p: Props) -> Arrival:
    away, run_start, last_inside = False, None, None
    for pt in points:
        if dest.outside(pt):
            away, run_start, last_inside = True, None, None
            continue
        if not away:
            continue
        if dest.inside(pt):
            if run_start is None:
                run_start = pt.time
            last_inside = pt
        if run_start is not None and pt.time - run_start >= p.arrival_dwell:
            return Arrival("ARRIVED", run_start)
    if run_start is None:
        return Arrival("NONE")
    standing = last_inside is not None and (last_inside.speed_kmh is None or last_inside.speed_kmh < p.moving_kmh)
    if standing and now - run_start >= p.arrival_dwell:
        return Arrival("ARRIVED", run_start)
    return Arrival("ARRIVING", run_start)


# ---- repository-level updates ------------------------------------------------------------------------------------
def _upd(conn, sql: str, d: dict, at=None, **extra) -> bool:
    return db.execute(conn, sql, t=d["tenant_id"], id=d["id"], at=None if at is None else times.to_db(at),
                      now=times.to_db(times.now()), **extra) > 0


def set_gps_status(conn, d: dict, status: str) -> bool:
    changed = _upd(conn, "UPDATE dbo.dispatches SET gps_status = :gps, gps_checked_at = :now WHERE (:t = 0 OR tenant_id = :t) "
                         "AND id = :id AND (gps_status IS NULL OR gps_status <> :gps)", d, gps=status)
    if not changed:
        _upd(conn, "UPDATE dbo.dispatches SET gps_checked_at = :now WHERE (:t = 0 OR tenant_id = :t) AND id = :id", d)
    return changed


def record_system_start(conn, d, at) -> bool:
    return _upd(conn, "UPDATE dbo.dispatches SET system_started_at = :at, gps_status = CASE WHEN gps_status IN "
                      "('PENDING','AT_ORIGIN') THEN 'DEPARTED' ELSE gps_status END, updated_at = :now "
                      "WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND system_started_at IS NULL", d, at)


def gps_start(conn, d, from_: tuple, at) -> bool:
    marks, params = dsp._in("f", from_)
    return _upd(conn, "UPDATE dbo.dispatches SET status = 'IN_PROGRESS', started_at = COALESCE(started_at, :at), "
                      "system_started_at = :at, start_method = 'GPS_AUTO', gps_status = 'DEPARTED', updated_at = :now "
                      f"WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND status IN ({marks}) AND system_started_at IS NULL",
                d, at, **params)


def gps_complete(conn, d, at) -> bool:
    return _upd(conn, "UPDATE dbo.dispatches SET status = 'COMPLETED', completed_at = COALESCE(completed_at, :at), "
                      "system_completed_at = :at, completion_method = 'GPS_AUTO', gps_status = 'ARRIVED', updated_at = :now "
                      "WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND status = 'IN_PROGRESS' "
                      "AND system_completed_at IS NULL", d, at)


def record_system_completion(conn, d, at) -> bool:
    return _upd(conn, "UPDATE dbo.dispatches SET system_completed_at = :at, gps_status = 'ARRIVED', updated_at = :now "
                      "WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND system_completed_at IS NULL", d, at)


def device_busy_for(conn, d, earliest_open_end) -> bool:
    return bool(db.scalar(conn, "SELECT COUNT(*) FROM dbo.dispatches WHERE tenant_id = :t AND device_id = :dv AND id <> :id "
                                "AND (status = 'IN_PROGRESS' OR (status IN ('ASSIGNED','ACCEPTED') AND scheduled_start < :s "
                                "AND scheduled_end >= :oe))", t=d["tenant_id"], dv=d["device_id"], id=d["id"],
                          s=d["scheduled_start"], oe=times.to_db(earliest_open_end)))


def link_trips(conn, d, frm, to, now) -> None:
    p = dict(t=d["tenant_id"], id=d["id"], dv=d["device_id"], f=times.to_db(frm), to=times.to_db(to), now=times.to_db(now))
    db.execute(conn, "UPDATE dbo.trips SET dispatch_id = NULL WHERE tenant_id = :t AND dispatch_id = :id "
                     "AND NOT (device_id = :dv AND start_time < :to AND COALESCE(end_time, :now) > :f)", **p)
    db.execute(conn, "UPDATE dbo.trips SET dispatch_id = :id WHERE tenant_id = :t AND device_id = :dv AND dispatch_id IS NULL "
                     "AND start_time < :to AND COALESCE(end_time, :now) > :f", **p)


def candidates(conn, now, p: Props) -> list[dict]:
    horizon = now + p.early_start_tolerance
    not_started_floor = now - p.overdue_grace
    in_progress_floor = not_started_floor - TRACKING_TAIL
    completed_floor = now - p.late_detection_grace
    sql = (dsp.SELECT + " WHERE (s.status IN ('ASSIGNED','ACCEPTED') AND s.origin_lat IS NOT NULL "
                        "AND s.destination_lat IS NOT NULL AND s.scheduled_start <= :h AND s.scheduled_end >= :ns) "
                        "OR (s.status = 'IN_PROGRESS' AND s.scheduled_end >= :ip) "
                        "OR (s.status = 'COMPLETED' AND s.completed_at >= :cf) ORDER BY s.scheduled_start, s.id")
    sql += (f" OFFSET 0 ROWS FETCH NEXT {int(p.max_dispatches_per_run)} ROWS ONLY" if conn.dialect.name == "mssql"
            else f" LIMIT {int(p.max_dispatches_per_run)}")
    return db.rows(conn, sql, h=times.to_db(horizon), ns=times.to_db(not_started_floor), ip=times.to_db(in_progress_floor),
                   cf=times.to_db(completed_floor))


# ---- evaluation ------------------------------------------------------------------------------------------------
@dataclass
class Evaluator:
    conn: object
    props: Props = field(default_factory=Props)

    def _points(self, d, frm, to) -> list[Point]:
        if not to > frm:
            return []
        rows = telemetry.positions(self.conn, d["tenant_id"], d["device_id"], frm, to, MAX_POINTS)
        if len(rows) >= MAX_POINTS:
            log.warning("Dispatch %s: more than %s positions between %s and %s; later points ignored", d["id"], MAX_POINTS, frm, to)
        return [Point(times.as_utc(r["device_time"]), r["lat"], r["lon"], r["speed_kmh"]) for r in rows]

    def _zone(self, lat, lon, radius) -> Zone:
        return Zone(lat, lon, radius if radius is not None else self.props.default_radius_m, self.props.exit_hysteresis_m)

    def _reload(self, d) -> dict:
        return dsp.find(self.conn, d["tenant_id"], d["id"]) or d

    def _departure(self, d, window_start, window_end, now) -> Departure:
        pts = self._points(d, window_start - self.props.origin_lookback, min(now, window_end))
        return detect_departure(pts, self._zone(d["origin_lat"], d["origin_lon"], d["origin_radius_m"]), window_start,
                                window_end, self.props)

    def _link(self, d, start, end, now) -> None:
        if end < start:
            end = start
        link_trips(self.conn, d, start - LINK_PAD, end + LINK_PAD, now)

    def evaluate(self, tenant_id: int, dispatch_id: int, now) -> int:
        d = dsp.find(self.conn, tenant_id, dispatch_id)
        if d is None:
            return 0
        return {"ASSIGNED": self.not_started, "ACCEPTED": self.not_started, "IN_PROGRESS": self.in_progress,
                "COMPLETED": self.completed}.get(d["status"], lambda *_: 0)(d, now)

    def not_started(self, d, now) -> int:
        p, c = self.props, self.conn
        if not dsp.has_gps_points(d):
            return 0
        ws = times.as_utc(d["scheduled_start"]) - p.early_start_tolerance
        we = times.as_utc(d["scheduled_end"]) + p.overdue_grace
        if now < ws or now > we:
            return 0
        dep = self._departure(d, ws, we, now)
        if dep.state != "DEPARTED":
            set_gps_status(c, d, dep.state)
            return 0
        if d["status"] not in p.auto_start_from:
            return 1 if record_system_start(c, d, dep.departed_at) else 0
        if device_busy_for(c, d, dep.departed_at):
            log.info("GPS departure of dispatch %s ignored: device %s is on another dispatch", d["id"], d["device_id"])
            set_gps_status(c, d, "AT_ORIGIN")
            return 0
        if not gps_start(c, d, p.auto_start_from, dep.departed_at):
            return 0
        log.info("Dispatch %s auto-started from GPS at %s", d["id"], dep.departed_at)
        tid = d["tenant_id"]
        audit.record(c, tid, None, "DISPATCH_GPS_START", "DISPATCH", d["id"], {"status": d["status"]},
                     {"status": "IN_PROGRESS", "systemStartedAt": times.format_api(dep.departed_at), "startMethod": "GPS_AUTO"})
        notifications.notify(c, tid, d["created_by"], notifications.TYPE_DISPATCH, 3, f"Trip started (GPS): {d['title']}",
                             f"{d['device_name']} left the origin at {times.format_api(dep.departed_at)}", "DISPATCH", d["id"])
        notifications.notify(c, tid, d["driver_user_id"], notifications.TYPE_DISPATCH, 3, f"Trip started: {d['title']}",
                             "Your trip was started automatically when the vehicle left the origin", "DISPATCH", d["id"])
        return 1 + self.in_progress(self._reload(d), now)

    def _late_system_start(self, d, now) -> int:
        p = self.props
        ws = times.as_utc(d["scheduled_start"]) - p.early_start_tolerance
        we = times.as_utc(d["scheduled_end"]) + p.overdue_grace
        dep = self._departure(d, ws, we, now)
        return 1 if dep.state == "DEPARTED" and record_system_start(self.conn, d, dep.departed_at) else 0

    def in_progress(self, d, now) -> int:
        p, c = self.props, self.conn
        changes = 0
        if d["system_started_at"] is None and dsp.has_gps_points(d):
            changes += self._late_system_start(d, now)
            d = self._reload(d)
        start = dsp.journey_start(d) or times.as_utc(d["scheduled_start"])
        if not dsp.has_gps_points(d):
            self._link(d, start, now, now)
            return changes
        arr = detect_arrival(self._points(d, start, now), self._zone(d["destination_lat"], d["destination_lon"],
                                                                      d["destination_radius_m"]), now, p)
        if arr.state == "ARRIVED":
            moved = p.auto_complete and gps_complete(c, d, arr.entered_at)
            if moved:
                log.info("Dispatch %s auto-completed from GPS at %s", d["id"], arr.entered_at)
                audit.record(c, d["tenant_id"], None, "DISPATCH_GPS_COMPLETE", "DISPATCH", d["id"],
                             {"status": "IN_PROGRESS"}, {"status": "COMPLETED", "completionMethod": "GPS_AUTO",
                                                        "systemCompletedAt": times.format_api(arr.entered_at)})
                notifications.notify(c, d["tenant_id"], d["created_by"], notifications.TYPE_DISPATCH, 3,
                                     f"Trip completed (GPS): {d['title']}",
                                     f"{d['device_name']} reached the destination at {times.format_api(arr.entered_at)}",
                                     "DISPATCH", d["id"])
                changes += 1
            elif record_system_completion(c, d, arr.entered_at):
                changes += 1
            self._link(d, start, arr.entered_at, now)
        elif arr.state == "ARRIVING":
            set_gps_status(c, d, "ARRIVING")
            self._link(d, start, now, now)
        else:
            if now > times.as_utc(d["scheduled_end"]) + p.overdue_grace:
                if set_gps_status(c, d, "NOT_REACHED"):
                    notifications.notify(c, d["tenant_id"], d["created_by"], notifications.TYPE_DISPATCH, 2,
                                         f"Destination not reached: {d['title']}",
                                         f"{d['device_name']} has not reached the destination; complete the trip manually",
                                         "DISPATCH", d["id"])
                    changes += 1
            elif d["system_started_at"] is not None:
                set_gps_status(c, d, "DEPARTED")
            self._link(d, start, now, now)
        return changes

    def completed(self, d, now) -> int:
        p, changes = self.props, 0
        if dsp.has_gps_points(d):
            if d["system_started_at"] is None:
                changes += self._late_system_start(d, now)
                d = self._reload(d)
            if d["system_completed_at"] is None and d["completed_at"] is not None:
                start = dsp.journey_start(d) or times.as_utc(d["scheduled_start"])
                until = min(now, times.as_utc(d["completed_at"]) + p.late_detection_grace)
                arr = detect_arrival(self._points(d, start, until), self._zone(d["destination_lat"], d["destination_lon"],
                                                                                d["destination_radius_m"]), until, p)
                if arr.state == "ARRIVED" and record_system_completion(self.conn, d, arr.entered_at):
                    changes += 1
                d = self._reload(d)
        start = dsp.journey_start(d) or times.as_utc(d["scheduled_start"])
        end = dsp.journey_end(d) or now
        self._link(d, start, end, now)
        return changes


def run_once(now: dt.datetime | None = None, props: Props | None = None) -> int:
    now = times.as_utc(now) if now else times.now()
    props = props or Props()
    with db.read_only() as c:
        cands = candidates(c, now, props)
    changes = 0
    for d in cands:
        try:
            with db.transaction() as c:
                changes += Evaluator(c, props).evaluate(d["tenant_id"], d["id"], now)
        except Exception as e:  # one dispatch never stops the others
            log.warning("Dispatch GPS evaluation failed: tenant=%s dispatch=%s: %s", d["tenant_id"], d["id"], e)
    return changes
