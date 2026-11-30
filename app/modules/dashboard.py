"""Dashboard (/api/v1/dashboard/*, /api/v1/devices/{id}/summary) and fleet health."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

from fastapi import APIRouter, Depends, Query

from .. import db
from ..common import envelope, ranges, times
from ..common.errors import ApiException, ErrorCode
from ..security.deps import require
from ..security.principal import AuthPrincipal
from . import alerts, dispatch, drivers, safety

router = APIRouter(prefix="/api/v1", tags=["dashboard"])
STATUS = ("CASE WHEN ls.status_code = 4 OR (d.expires_at IS NOT NULL AND d.expires_at < :now) THEN 'EXPIRED' "
          "WHEN ls.status_code IS NULL OR ls.status_code = 3 THEN 'NEVER_ONLINE' WHEN ls.status_code = 0 THEN 'OFFLINE' "
          "WHEN ls.status_code = 1 THEN 'DRIVING' WHEN ls.status_code = 2 THEN 'PARKED' ELSE 'IDLING' END")
STATUSES = ["DRIVING", "IDLING", "PARKED", "OFFLINE", "NEVER_ONLINE", "EXPIRED"]
LABELS = {"DRIVING": "Driving", "IDLING": "Idling", "PARKED": "Parked", "OFFLINE": "Offline", "NEVER_ONLINE": "Never online",
          "EXPIRED": "Service expired"}
OPEN = alerts.OPEN_SQL
DISPATCH_STATUSES = ["ASSIGNED", "ACCEPTED", "DECLINED", "IN_PROGRESS", "COMPLETED", "CANCELLED"]


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


def _i(v) -> int:
    return int(v or 0)


def _today():
    start = times.utc_day_start(times.today_utc())
    return start, start + dt.timedelta(days=1)


def _to_date(v) -> dt.date:
    return v if isinstance(v, dt.date) and not isinstance(v, dt.datetime) else dt.date.fromisoformat(str(v)[:10])


# ---- pieces ---------------------------------------------------------------------------------------------------------
def status_counts(conn, tenant_id: int) -> dict[str, int]:
    rows = db.rows(conn, f"SELECT x.status, COUNT(*) AS n FROM (SELECT {STATUS} AS status FROM dbo.devices d "
                         "LEFT JOIN dbo.device_latest_state ls ON ls.device_id = d.id WHERE (:t = 0 OR d.tenant_id = :t) "
                         "AND d.deleted_at IS NULL) x GROUP BY x.status", t=tenant_id, now=times.to_db(times.now()))
    return {r["status"]: _i(r["n"]) for r in rows}


def vehicles(conn, tenant_id: int) -> dict:
    c = status_counts(conn, tenant_id)
    driving, idling, parked = c.get("DRIVING", 0), c.get("IDLING", 0), c.get("PARKED", 0)
    return {"total": sum(c.values()), "online": driving + idling + parked, "offline": c.get("OFFLINE", 0),
            "neverOnline": c.get("NEVER_ONLINE", 0), "expired": c.get("EXPIRED", 0), "driving": driving, "idling": idling,
            "parked": parked}


def status_distribution(conn, tenant_id: int) -> list[dict]:
    c = status_counts(conn, tenant_id)
    total = sum(c.values())
    return [{"status": s, "label": LABELS[s], "count": c.get(s, 0),
             "percent": 0 if total == 0 else round(c.get(s, 0) * 1000.0 / total) / 10.0} for s in STATUSES]


def active_trips(conn, tenant_id: int) -> dict:
    start, end = _today()
    p = {"t": tenant_id, "f": times.to_db(start), "e": times.to_db(end)}
    t = db.one(conn, "SELECT (SELECT COUNT(*) FROM dbo.trips WHERE (:t = 0 OR tenant_id = :t) AND end_time IS NULL) AS open_trips, "
                     "(SELECT COUNT(*) FROM dbo.trips WHERE (:t = 0 OR tenant_id = :t) AND start_time >= :f) AS trips_today, "
                     "(SELECT COALESCE(SUM(distance_km), 0) FROM dbo.trips WHERE (:t = 0 OR tenant_id = :t) "
                     "AND start_time >= :f) AS distance_today, (SELECT COUNT(*) FROM dbo.dispatches "
                     "WHERE (:t = 0 OR tenant_id = :t) AND status = 'IN_PROGRESS') AS in_progress", **p)
    by_status = {s: 0 for s in DISPATCH_STATUSES}
    for r in db.rows(conn, "SELECT status, COUNT(*) AS n FROM dbo.dispatches WHERE (:t = 0 OR tenant_id = :t) "
                           "AND scheduled_start < :e AND scheduled_end > :f GROUP BY status", **p):
        by_status[r["status"]] = _i(r["n"])
    return {"tripsInProgress": _i(t["open_trips"]), "dispatchesInProgress": _i(t["in_progress"]),
            "dispatchesToday": sum(by_status.values()), "dispatchesTodayByStatus": by_status,
            "tripsToday": _i(t["trips_today"]), "distanceTodayKm": Decimal(str(t["distance_today"] or 0))}


def safety_summary(conn, tenant_id: int, frm, to) -> dict:
    if frm is None and to is None:
        start, end = _today()
    else:
        r = ranges.of(frm, to, dt.timedelta(days=1), dt.timedelta(days=92))
        start, end = r.start, r.end
    p = {"t": tenant_id, "f": times.to_db(start), "to": times.to_db(end)}
    base = (alerts.from_sql(conn.dialect.name) + " WHERE (:t = 0 OR a.tenant_id = :t) AND a.alarm_time >= :f "
            "AND a.alarm_time < :to" + safety.SAFETY_ONLY)
    t = db.one(conn, f"SELECT COUNT(*) AS total, SUM(CASE WHEN a.handling_status IN {OPEN} THEN 1 ELSE 0 END) AS open_count, "
                     "SUM(CASE WHEN a.severity = 1 THEN 1 ELSE 0 END) AS severe, "
                     "SUM(CASE WHEN t.category = 3 THEN 0 ELSE 1 END) AS ai, "
                     "SUM(CASE WHEN t.category = 3 THEN 1 ELSE 0 END) AS routine" + base, **p)
    by_sev = {"1": 0, "2": 0, "3": 0, "4": 0}
    for r in db.rows(conn, "SELECT a.severity, COUNT(*) AS n" + base + " GROUP BY a.severity", **p):
        by_sev[str(r["severity"])] = _i(r["n"])
    latest, _ = alerts.search_alerts(conn, tenant_id, alerts.Filter(frm=start, to=end, status=list(alerts.OPEN)), 1, 5,
                                     safety_only=True, default_range=dt.timedelta(days=1), max_range=dt.timedelta(days=92))
    return {"from": _f(start), "to": _f(end), "total": _i(t["total"]), "open": _i(t["open_count"]),
            "severe": _i(t["severe"]), "ai": _i(t["ai"]), "routine": _i(t["routine"]), "bySeverity": by_sev,
            "latestOpen": latest}


def device_health(conn, tenant_id: int) -> dict:
    now = times.now()
    h = db.one(conn, "SELECT SUM(CASE WHEN ls.received_at IS NOT NULL AND ls.received_at < :stale THEN 1 ELSE 0 END) AS stale, "
                     "SUM(CASE WHEN ls.battery_pct IS NOT NULL AND ls.battery_pct < 20 THEN 1 ELSE 0 END) AS low_battery, "
                     "SUM(CASE WHEN ls.video_capable = 1 OR d.camera_count > 0 THEN 1 ELSE 0 END) AS video, "
                     "SUM(CASE WHEN d.expires_at >= :now AND d.expires_at < :soon THEN 1 ELSE 0 END) AS service_soon, "
                     "SUM(CASE WHEN d.insurance_due_at < :soon THEN 1 ELSE 0 END) AS insurance_soon, "
                     "SUM(CASE WHEN d.maintenance_due_at < :soon THEN 1 ELSE 0 END) AS maintenance_soon "
                     "FROM dbo.devices d LEFT JOIN dbo.device_latest_state ls ON ls.device_id = d.id "
                     "WHERE (:t = 0 OR d.tenant_id = :t) AND d.deleted_at IS NULL", t=tenant_id, now=times.to_db(now),
               stale=times.to_db(now - dt.timedelta(hours=24)), soon=times.to_db(now + dt.timedelta(days=30)))
    v = vehicles(conn, tenant_id)
    return {"online": v["online"], "offline": v["offline"], "neverOnline": v["neverOnline"], "expired": v["expired"],
            "staleOver24h": _i(h["stale"]), "lowBattery": _i(h["low_battery"]), "videoCapable": _i(h["video"]),
            "serviceExpiring30Days": _i(h["service_soon"]), "insuranceDue30Days": _i(h["insurance_soon"]),
            "maintenanceDue30Days": _i(h["maintenance_soon"])}


def operations(conn, me: AuthPrincipal) -> dict:
    today = times.today_utc()
    o = db.one(conn, "SELECT (SELECT COUNT(*) FROM dbo.driver_leave_requests WHERE (:t = 0 OR tenant_id = :t) "
                     "AND status = 'PENDING') AS leave, (SELECT COUNT(*) FROM dbo.dispatch_swap_requests "
                     "WHERE (:t = 0 OR tenant_id = :t) AND status = 'PENDING') AS swaps, "
                     "(SELECT COUNT(DISTINCT driver_id) FROM dbo.driver_leave_requests WHERE (:t = 0 OR tenant_id = :t) "
                     "AND status = 'APPROVED' AND start_date <= :day AND end_date >= :day) AS on_leave, "
                     "(SELECT COUNT(*) FROM dbo.drivers WHERE (:t = 0 OR tenant_id = :t) AND deleted_at IS NULL "
                     "AND status = 'ACTIVE') AS drivers, (SELECT COUNT(*) FROM dbo.drivers WHERE (:t = 0 OR tenant_id = :t) "
                     "AND deleted_at IS NULL AND licence_expires_on IS NOT NULL AND licence_expires_on <= :soon) AS licences",
               t=me.tenant_id, day=today, soon=today + dt.timedelta(days=30))
    unread = db.scalar(conn, "SELECT COUNT(*) FROM dbo.notifications WHERE (:t = 0 OR tenant_id = :t) AND user_id = :u "
                             "AND read_at IS NULL", t=me.tenant_id, u=me.user_id)
    return {"pendingLeaveRequests": _i(o["leave"]), "pendingSwapRequests": _i(o["swaps"]),
            "driversOnLeaveToday": _i(o["on_leave"]), "activeDrivers": _i(o["drivers"]),
            "licencesExpiring30Days": _i(o["licences"]), "unreadNotifications": _i(unread)}


def overview(conn, me: AuthPrincipal) -> dict:
    return {"generatedAt": _f(times.now()), "vehicles": vehicles(conn, me.tenant_id), "trips": active_trips(conn, me.tenant_id),
            "safety": safety_summary(conn, me.tenant_id, None, None), "health": device_health(conn, me.tenant_id),
            "operations": operations(conn, me)}


def trends(conn, tenant_id: int, frm, to) -> list[dict]:
    rng = ranges.of(frm, to, dt.timedelta(days=14), dt.timedelta(days=92))
    p = {"t": tenant_id, "f": times.to_db(rng.start), "to": times.to_db(rng.end)}
    day = lambda col: safety._d(conn, f"CAST({col} AS date)", f"date({col})")
    a = {_to_date(r["day"]): r for r in db.rows(
        conn, f"SELECT {day('alarm_time')} AS day, COUNT(*) AS n, SUM(CASE WHEN severity = 1 THEN 1 ELSE 0 END) AS severe "
              f"FROM dbo.alarms WHERE (:t = 0 OR tenant_id = :t) AND alarm_time >= :f AND alarm_time < :to "
              f"GROUP BY {day('alarm_time')}", **p)}
    t = {_to_date(r["day"]): r for r in db.rows(
        conn, f"SELECT {day('start_time')} AS day, COUNT(*) AS n, COALESCE(SUM(distance_km), 0) AS km FROM dbo.trips "
              f"WHERE (:t = 0 OR tenant_id = :t) AND start_time >= :f AND start_time < :to GROUP BY {day('start_time')}", **p)}
    out, d = [], rng.start.date()
    last = (rng.end - dt.timedelta(milliseconds=1)).date()
    while d <= last:
        ar, tr = a.get(d), t.get(d)
        out.append({"day": d, "alarms": _i(ar and ar["n"]), "severeAlarms": _i(ar and ar["severe"]),
                    "trips": _i(tr and tr["n"]), "distanceKm": Decimal(str(tr["km"])) if tr and tr["km"] is not None else Decimal(0)})
        d += dt.timedelta(days=1)
    return out


VEHICLE_COLS = ["id", "name", "terminal_no", "vendor_vehicle_id", "group_id", "group_name", "sim_number", "plate_color",
                "camera_count", "frame_no", "remark", "activated_at", "expires_at", "insurance_due_at", "maintenance_due_at",
                "terminal_model", "firmware_version"]
STATE_COLS = ["device_time", "received_at", "lat", "lon", "speed_kmh", "direction_deg", "mileage_km", "status_code", "acc_on",
              "battery_pct", "gsm_signal", "network_type", "active_alarm", "video_capable"]
DATE_COLS = {"activated_at", "expires_at", "insurance_due_at", "maintenance_due_at", "device_time", "received_at"}


def _camel(c: str) -> str:
    head, *rest = c.split("_")
    return head + "".join(x.capitalize() for x in rest)


def _pick(row: dict, cols: list[str]) -> dict:
    return {_camel(c): (_f(row[c]) if c in DATE_COLS else row[c]) for c in cols}


def vehicle_summary(conn, tenant_id: int, device_id: int) -> dict:
    now = times.now()
    row = db.one(conn, "SELECT d.id, d.name, d.terminal_no, d.vendor_vehicle_id, d.group_id, g.name AS group_name, d.sim_number, "
                       "d.plate_color, d.camera_count, d.frame_no, d.remark, d.activated_at, d.expires_at, d.insurance_due_at, "
                       "d.maintenance_due_at, d.driver_name, d.driver_phone, d.terminal_model, d.firmware_version, "
                       "ls.device_time, ls.received_at, ls.lat, ls.lon, ls.speed_kmh, ls.direction_deg, ls.mileage_km, "
                       f"ls.status_code, ls.acc_on, ls.battery_pct, ls.gsm_signal, ls.network_type, ls.active_alarm, "
                       f"ls.video_capable, {STATUS} AS status FROM dbo.devices d "
                       "LEFT JOIN dbo.device_groups g ON g.id = d.group_id "
                       "LEFT JOIN dbo.device_latest_state ls ON ls.device_id = d.id "
                       "WHERE (:t = 0 OR d.tenant_id = :t) AND d.id = :id AND d.deleted_at IS NULL",
                 t=tenant_id, id=device_id, now=times.to_db(now))
    if not row:
        raise ApiException.not_found("Device")
    start, _ = _today()
    t = db.one(conn, "SELECT (SELECT COUNT(*) FROM dbo.trips WHERE (:t = 0 OR tenant_id = :t) AND device_id = :id "
                     "AND start_time >= :f) AS trips, (SELECT COALESCE(SUM(distance_km), 0) FROM dbo.trips "
                     "WHERE (:t = 0 OR tenant_id = :t) AND device_id = :id AND start_time >= :f) AS distance_km, "
                     "(SELECT COUNT(*) FROM dbo.alarms WHERE (:t = 0 OR tenant_id = :t) AND device_id = :id "
                     "AND alarm_time >= :f) AS alarms, (SELECT COUNT(*) FROM dbo.alarms WHERE (:t = 0 OR tenant_id = :t) "
                     f"AND device_id = :id AND handling_status IN {OPEN}) AS open_alarms",
               t=tenant_id, id=device_id, f=times.to_db(start))
    recent, _ = alerts.search_alerts(conn, tenant_id, alerts.Filter(frm=now - dt.timedelta(days=30),
                                                                      to=now + dt.timedelta(milliseconds=1),
                                                                      deviceIds=[device_id]), 1, 5)
    disp, _ = dispatch.search(conn, tenant_id, now - dt.timedelta(hours=12), now + dt.timedelta(hours=24),
                              ["IN_PROGRESS", "ACCEPTED", "ASSIGNED"], None, device_id, 1, 1)
    cur = drivers.current_of_device(conn, tenant_id, device_id, now)
    status = row["status"]
    return {"vehicle": _pick(row, VEHICLE_COLS), "status": status, "statusLabel": LABELS[status],
            "state": _pick(row, STATE_COLS), "currentDriver": drivers.assignment_dto(cur) if cur else None,
            "vendorDriverName": row["driver_name"],
            "today": {"trips": _i(t["trips"]), "distanceKm": Decimal(str(t["distance_km"] or 0)), "alarms": _i(t["alarms"])},
            "openAlerts": _i(t["open_alarms"]), "recentAlerts": recent,
            "currentDispatch": dispatch.dto(disp[0]) if disp else None}


# ---- fleet health ---------------------------------------------------------------------------------------------------
MAX_PER_ISSUE = 100


def fleet_health(conn, tenant_id: int, offline_hours: int, low_battery_pct: int, expiring_days: int) -> dict:
    now = times.now()
    rows = db.rows(conn, "SELECT d.id, d.name, d.terminal_no, d.expires_at, s.received_at, s.battery_pct, s.status_code "
                         "FROM dbo.devices d LEFT JOIN dbo.device_latest_state s ON s.device_id = d.id "
                         "WHERE (:t = 0 OR d.tenant_id = :t) AND d.deleted_at IS NULL", t=tenant_id)
    counts = {k: 0 for k in ("OFFLINE_LONG", "NEVER_ONLINE", "LOW_BATTERY", "EXPIRED", "EXPIRING")}
    issues, healthy = [], 0
    stale, expiring = now - dt.timedelta(hours=offline_hours), now + dt.timedelta(days=expiring_days)

    def add(r, issue, detail, since):
        counts[issue] += 1
        if counts[issue] <= MAX_PER_ISSUE:
            issues.append({"deviceId": r["id"], "deviceName": r["name"], "terminalNo": r["terminal_no"], "issue": issue,
                           "detail": detail, "since": _f(since)})
    for r in rows:
        before = sum(counts.values())
        received = times.as_utc(r["received_at"]) if r["received_at"] is not None else None
        expires = times.as_utc(r["expires_at"]) if r["expires_at"] is not None else None
        battery = r["battery_pct"]
        if received is None or r["status_code"] == 3:
            add(r, "NEVER_ONLINE", "No position received yet", None)
        elif received < stale:
            add(r, "OFFLINE_LONG", f"No data for {int((now - received).total_seconds() // 3600)} h", received)
        if battery is not None and battery < low_battery_pct:
            add(r, "LOW_BATTERY", f"Battery {battery}%", received)
        if expires is not None and expires < now:
            add(r, "EXPIRED", "Service expired", expires)
        elif expires is not None and expires < expiring:
            add(r, "EXPIRING", f"Service expires in {(expires - now).days} days", expires)
        if sum(counts.values()) == before:
            healthy += 1
    return {"generatedAt": _f(now), "offlineHours": offline_hours, "lowBatteryPct": low_battery_pct,
            "expiringDays": expiring_days, "deviceCount": len(rows), "healthyCount": healthy, "counts": counts,
            "issues": issues}


# ---- endpoints ------------------------------------------------------------------------------------------------------
READ = "device.read"


@router.get("/dashboard/fleet-health")
def fleet_health_ep(offlineHours: int = Query(24, ge=1, le=720), lowBatteryPct: int = Query(20, ge=1, le=100),
                    expiringDays: int = Query(30, ge=1, le=366), me: AuthPrincipal = Depends(require(READ))):
    with db.read_only() as c:
        return envelope.ok(fleet_health(c, me.tenant_id, offlineHours, lowBatteryPct, expiringDays))


@router.get("/dashboard/overview")
def overview_ep(me: AuthPrincipal = Depends(require(READ))):
    with db.read_only() as c:
        return envelope.ok(overview(c, me))


@router.get("/dashboard/vehicles")
def vehicles_ep(me: AuthPrincipal = Depends(require(READ))):
    with db.read_only() as c:
        return envelope.ok(vehicles(c, me.tenant_id))


@router.get("/dashboard/fleet-status")
def fleet_status_ep(me: AuthPrincipal = Depends(require(READ))):
    with db.read_only() as c:
        return envelope.listing(status_distribution(c, me.tenant_id))


@router.get("/dashboard/active-trips")
def active_trips_ep(me: AuthPrincipal = Depends(require(READ))):
    with db.read_only() as c:
        return envelope.ok(active_trips(c, me.tenant_id))


@router.get("/dashboard/safety-events")
def safety_ep(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
              me: AuthPrincipal = Depends(require("alarm.read"))):
    if not me.has(READ):
        raise ApiException(ErrorCode.FORBIDDEN)
    with db.read_only() as c:
        return envelope.ok(safety_summary(c, me.tenant_id, frm, to))


@router.get("/dashboard/device-health")
def device_health_ep(me: AuthPrincipal = Depends(require(READ))):
    with db.read_only() as c:
        return envelope.ok(device_health(c, me.tenant_id))


@router.get("/dashboard/trends")
def trends_ep(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
              me: AuthPrincipal = Depends(require(READ))):
    with db.read_only() as c:
        return envelope.listing(trends(c, me.tenant_id, frm, to))


@router.get("/devices/{did}/summary")
def vehicle_ep(did: int, me: AuthPrincipal = Depends(require(READ))):
    with db.read_only() as c:
        return envelope.ok(vehicle_summary(c, me.tenant_id, did))
