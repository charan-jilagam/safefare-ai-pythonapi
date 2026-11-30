"""Mobile app API (/api/v1/mobile/*): alert summaries / lists and trip stages for the fleet-manager app."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Query

from .. import db
from ..common import envelope, ranges, times
from ..common.errors import ApiException, ErrorCode
from ..security.deps import current_user
from ..security.principal import AuthPrincipal
from . import alerts, dispatch

router = APIRouter(prefix="/api/v1/mobile", tags=["mobile"])
MAX_PREVIEW = 20
SEVERITIES = [("HIGH", 1, "Severe"), ("MEDIUM", 2, "Moderate"), ("LOW", 3, "General"), ("NORMAL", 4, "Notice")]
CATEGORIES = {"ALL": None, "AI_EVENTS": "AI", "ALARMS": "ROUTINE"}
STAGES = ("CURRENT", "UPCOMING", "COMPLETED")


def needs(*codes):
    def dep(me: AuthPrincipal = Depends(current_user)) -> AuthPrincipal:
        if not all(me.has(c) for c in codes):
            raise ApiException(ErrorCode.FORBIDDEN)
        return me
    return dep


def _sev_of(level) -> tuple[str, int, str]:
    return next((s for s in SEVERITIES if s[1] == level), SEVERITIES[3]) if level is not None and level <= 3 else SEVERITIES[3]


def _parse_severity(value: str | None):
    if value is None or not value.strip():
        return None
    for s in SEVERITIES:
        if s[0] == value.strip().upper():
            return s
    raise ApiException(ErrorCode.INVALID_VALUE, "severity must be HIGH, MEDIUM, LOW or NORMAL")


def _parse_category(value: str | None) -> str | None:
    key = (value or "ALL").strip().upper() or "ALL"
    if key not in CATEGORIES:
        raise ApiException(ErrorCode.INVALID_VALUE, "category must be ALL, AI_EVENTS or ALARMS")
    return CATEGORIES[key]


def _filter(f: dict, severity=None, kind=None) -> alerts.Filter:
    sev = None
    if severity is not None:
        sev = [4, 5, 6, 7, 8, 9] if severity[1] == 4 else [severity[1]]
    return alerts.Filter(frm=f["from"], to=f["to"], openOnly=f["openOnly"], deviceIds=[f["deviceId"]] if f["deviceId"] else None,
                         driverId=f["driverId"], severity=sev, kind=kind)


def alert_dto(a: dict) -> dict:
    name, level, label = _sev_of(a["severity"])
    return {"id": a["id"], "alarmTime": a["alarmTime"], "severity": name, "severityLevel": a["severity"],
            "severityLabel": label, "category": "ALARM" if a["kind"] == "ROUTINE" else "AI_EVENT",
            "alarmTypeId": a["alarmTypeId"], "alarmName": a["alarmName"], "deviceId": a["deviceId"],
            "deviceName": a["deviceName"], "terminalNo": a["terminalNo"], "driverId": a["driverId"],
            "driverName": a["driverName"], "speedKmh": a["speedKmh"], "lat": a["lat"], "lon": a["lon"],
            "address": a["address"], "durationSeconds": a["durationSeconds"], "mediaStatus": a["mediaStatus"],
            "handlingStatus": a["handlingStatus"]}


def severity_summary(conn, tenant_id: int, f: dict, category: str | None, preview: int) -> dict:
    rng = ranges.of(f["from"], f["to"], alerts.DEFAULT_RANGE, alerts.MAX_RANGE)
    kind = _parse_category(category)
    base = {**f, "from": rng.start, "to": rng.end}
    where, p = alerts.where_clause(tenant_id, _filter(base))
    counts = db.rows(conn, "SELECT a.severity, CASE WHEN t.category = 3 THEN 'ROUTINE' ELSE 'AI' END AS kind, COUNT(*) AS total, "
                           f"SUM(CASE WHEN a.handling_status IN {alerts.OPEN_SQL} THEN 1 ELSE 0 END) AS open_count"
                           + alerts.from_sql(conn.dialect.name) + where + " GROUP BY a.severity, "
                           "CASE WHEN t.category = 3 THEN 'ROUTINE' ELSE 'AI' END", **alerts._sql_params(p))
    buckets, tot = [], dict(all=0, ai=0, routine=0, open=0)
    for s in SEVERITIES:
        c = {"AI": [0, 0], "ROUTINE": [0, 0]}
        for k in counts:
            if _sev_of(k["severity"])[0] == s[0]:
                c[k["kind"]][0] += int(k["total"] or 0)
                c[k["kind"]][1] += int(k["open_count"] or 0)
        latest = []
        if preview > 0:
            rows, _ = alerts.search_alerts(conn, tenant_id, _filter(base, s, kind), 1, preview)
            latest = [alert_dto(r) for r in rows]
        a, r = c["AI"], c["ROUTINE"]
        buckets.append({"severity": s[0], "severityLevel": s[1], "severityLabel": s[2], "alerts": a[0] + r[0], "aiEvents": a[0],
                        "alarms": r[0], "open": a[1] + r[1], "openAiEvents": a[1], "openAlarms": r[1], "latest": latest})
        tot["all"] += a[0] + r[0]; tot["ai"] += a[0]; tot["routine"] += r[0]; tot["open"] += a[1] + r[1]
    return {"from": alerts._f(rng.start), "to": alerts._f(rng.end), "openOnly": f["openOnly"], "totalAlerts": tot["all"],
            "totalAiEvents": tot["ai"], "totalAlarms": tot["routine"], "totalOpen": tot["open"], "severities": buckets}


def trip_stage(conn, tenant_id, stage, now, completed, upcoming_to, driver_id, device_id, page_number, page_size):
    frm, to = (completed.start, completed.end) if stage == "COMPLETED" else (now, upcoming_to)
    rows, total = dispatch.search_stage(conn, tenant_id, stage, now, frm, to, driver_id, device_id, page_number,
                                        min(page_size, 100))
    return [dispatch.dto(r) for r in rows], total


def trip_summary(conn, tenant_id, frm, to, upcoming_days, driver_id, device_id, preview) -> dict:
    now = times.now()
    completed = ranges.of(frm, to, alerts.DEFAULT_RANGE, alerts.MAX_RANGE)
    upcoming_to = now + dt.timedelta(days=upcoming_days)
    stages = []
    for st in STAGES:
        items, total = trip_stage(conn, tenant_id, st, now, completed, upcoming_to, driver_id, device_id, 1, max(1, preview))
        stages.append({"stage": st, "count": total, "latest": items if preview > 0 else []})
    return {"now": alerts._f(now), "completedFrom": alerts._f(completed.start), "completedTo": alerts._f(completed.end),
            "upcomingTo": alerts._f(upcoming_to), "stages": stages}


def _f(frm, to, open_only, device_id, driver_id) -> dict:
    return {"from": frm, "to": to, "openOnly": open_only, "deviceId": device_id, "driverId": driver_id}


def _list(me, f, severity, category, page_number, page_size):
    s = _parse_severity(severity)
    kind = _parse_category(category)
    with db.read_only() as c:
        rows, total = alerts.search_alerts(c, me.tenant_id, _filter(f, s, kind), page_number, page_size)
    return envelope.page([alert_dto(r) for r in rows], total)


ALERTS, TRIPS = needs("alarm.read"), needs("dispatch.read")


@router.get("/home")
def home(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None, openOnly: bool = False,
         deviceId: int | None = None, driverId: int | None = None, upcomingDays: int = Query(7, ge=1, le=92),
         preview: int = Query(3, ge=0, le=MAX_PREVIEW), me: AuthPrincipal = Depends(needs("alarm.read", "dispatch.read"))):
    with db.read_only() as c:
        return envelope.ok({"alerts": severity_summary(c, me.tenant_id, _f(frm, to, openOnly, deviceId, driverId), None, preview),
                            "trips": trip_summary(c, me.tenant_id, frm, to, upcomingDays, driverId, deviceId, preview)})


@router.get("/alerts/severity-summary")
def severity_summary_ep(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
                        openOnly: bool = False, deviceId: int | None = None, driverId: int | None = None,
                        category: str | None = None, preview: int = Query(3, ge=0, le=MAX_PREVIEW),
                        me: AuthPrincipal = Depends(ALERTS)):
    with db.read_only() as c:
        return envelope.ok(severity_summary(c, me.tenant_id, _f(frm, to, openOnly, deviceId, driverId), category, preview))


@router.get("/alerts")
def alerts_ep(severity: str | None = None, category: str | None = None, frm: dt.datetime | None = Query(None, alias="from"),
              to: dt.datetime | None = None, openOnly: bool = False, deviceId: int | None = None, driverId: int | None = None,
              pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100), me: AuthPrincipal = Depends(ALERTS)):
    return _list(me, _f(frm, to, openOnly, deviceId, driverId), severity, category, pageNumber, pageSize)


@router.get("/ai-events")
def ai_events(severity: str | None = None, frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
              openOnly: bool = False, deviceId: int | None = None, driverId: int | None = None,
              pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100), me: AuthPrincipal = Depends(ALERTS)):
    return _list(me, _f(frm, to, openOnly, deviceId, driverId), severity, "AI_EVENTS", pageNumber, pageSize)


@router.get("/alarms")
def alarms_ep(severity: str | None = None, frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
              openOnly: bool = False, deviceId: int | None = None, driverId: int | None = None,
              pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100), me: AuthPrincipal = Depends(ALERTS)):
    return _list(me, _f(frm, to, openOnly, deviceId, driverId), severity, "ALARMS", pageNumber, pageSize)


@router.get("/trips/summary")
def trips_summary_ep(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
                     upcomingDays: int = Query(7, ge=1, le=92), driverId: int | None = None, deviceId: int | None = None,
                     preview: int = Query(3, ge=0, le=MAX_PREVIEW), me: AuthPrincipal = Depends(TRIPS)):
    with db.read_only() as c:
        return envelope.ok(trip_summary(c, me.tenant_id, frm, to, upcomingDays, driverId, deviceId, preview))


@router.get("/trips")
def trips_ep(stage: str, frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
             upcomingDays: int = Query(7, ge=1, le=92), driverId: int | None = None, deviceId: int | None = None,
             pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100), me: AuthPrincipal = Depends(TRIPS)):
    st = (stage or "").strip().upper()
    if st not in STAGES:
        raise ApiException(ErrorCode.INVALID_VALUE, "stage must be CURRENT, UPCOMING or COMPLETED")
    now = times.now()
    with db.read_only() as c:
        items, total = trip_stage(c, me.tenant_id, st, now, ranges.of(frm, to, alerts.DEFAULT_RANGE, alerts.MAX_RANGE),
                                  now + dt.timedelta(days=upcomingDays), driverId, deviceId, pageNumber, pageSize)
    return envelope.page(items, total)
