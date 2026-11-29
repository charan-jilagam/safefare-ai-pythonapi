"""Alerts: the handling workflow over stored alarms (search, ranking, ack/assign/resolve/dismiss/reopen, 5-step flow).

SQL shape differs from the Java OUTER APPLY (not portable): the driver and assignee are scalar subqueries in a
derived table aliased `a`, so every `a.<column>` reference keeps working on SQL Server and on the SQLite test DB."""
from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, Field, field_validator

from .. import db
from ..common import audit, envelope, paging, ranges, times
from ..common.errors import ApiException, ErrorCode
from ..common.util import blank_to_none, in_clause
from ..security.deps import require
from ..security.principal import AuthPrincipal
from ..vendor import media
from . import devices_repo, notifications

router = APIRouter(prefix="/api/v1", tags=["alerts"])

OPEN = ("NEW", "ACKNOWLEDGED", "IN_PROGRESS")
CLOSED = ("RESOLVED", "DISMISSED")
OUTCOMES = ("CONFIRMED_ALARM", "FALSE_POSITIVE", "TEST", "DISPATCH_EMERGENCY", "DISPATCH_TERMINAL", "VOICE_COMMAND")
DEFAULT_RANGE, MAX_RANGE = dt.timedelta(days=7), dt.timedelta(days=92)
STEP_LABELS = ["Acknowledge and review the evidence", "Contact the driver",
               "Take action (voice command, terminal dispatch or emergency dispatch)", "Verify the outcome",
               "Close with an outcome"]
PASSENGER_COUNT_MISMATCH = 100001
OPEN_SQL = "('NEW','ACKNOWLEDGED','IN_PROGRESS')"
KIND_FILTER = ("(:kind IS NULL OR (:kind = 'AI' AND t.category IN (1, 2, 4, 5)) "
               "OR (:kind = 'ROUTINE' AND t.category = 3))")


def _top1(dialect: str, col: str, frm_where_order: str) -> str:
    if dialect == "mssql":
        return f"(SELECT TOP 1 {col} {frm_where_order})"
    return f"(SELECT {col} {frm_where_order} LIMIT 1)"


def from_sql(dialect: str) -> str:
    drv = _top1(dialect, "x.driver_id",
                "FROM dbo.device_driver_assignments x WHERE x.tenant_id = al.tenant_id AND x.device_id = al.device_id "
                "AND x.assigned_from <= al.alarm_time AND (x.assigned_to IS NULL OR x.assigned_to > al.alarm_time) "
                "ORDER BY x.assigned_from DESC")
    asg = _top1(dialect, "aa.assignee_user_id",
                "FROM dbo.alarm_actions aa WHERE aa.alarm_id = al.id AND aa.alarm_time = al.alarm_time "
                "AND aa.action_type = 'ASSIGN' ORDER BY aa.created_at DESC, aa.id DESC")
    return (f" FROM (SELECT al.*, {drv} AS ad_driver_id, {asg} AS assignee_user_id FROM dbo.alarms al) a"
            " JOIN dbo.devices d ON d.id = a.device_id JOIN dbo.alarm_types t ON t.id = a.alarm_type_id"
            " LEFT JOIN dbo.drivers r ON r.id = COALESCE(a.driver_id, a.ad_driver_id)"
            " LEFT JOIN dbo.users u ON u.id = a.assignee_user_id")


SELECT = ("SELECT a.id, a.tenant_id, a.vendor_alarm_id, a.alarm_time, a.ended_at, a.device_id, d.name AS device_name, "
          "d.terminal_no, a.alarm_type_id, t.label AS alarm_name, t.category, a.severity, a.speed_kmh, a.lat, a.lon, "
          "a.address, a.duration_seconds, a.media_status, a.handling_status, a.handling_outcome, a.handled_by, "
          "a.handled_at, r.id AS driver_id, r.name AS driver_name, a.assignee_user_id, u.display_name AS assignee_name")


def kind_of(category) -> str | None:
    return None if category is None else ("ROUTINE" if category == 3 else "AI")


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


def row_dto(r: dict) -> dict:
    return {"id": r["id"], "vendorAlarmId": r["vendor_alarm_id"], "alarmTime": _f(r["alarm_time"]),
            "endedAt": _f(r["ended_at"]), "deviceId": r["device_id"], "deviceName": r["device_name"],
            "terminalNo": r["terminal_no"], "alarmTypeId": r["alarm_type_id"], "alarmName": r["alarm_name"],
            "kind": kind_of(r["category"]), "severity": r["severity"], "speedKmh": r["speed_kmh"], "lat": r["lat"],
            "lon": r["lon"], "address": r["address"], "durationSeconds": r["duration_seconds"],
            "mediaStatus": r["media_status"], "handlingStatus": r["handling_status"],
            "handlingOutcome": r["handling_outcome"], "handledBy": r["handled_by"], "handledAt": _f(r["handled_at"]),
            "driverId": r["driver_id"], "driverName": r["driver_name"], "assigneeUserId": r["assignee_user_id"],
            "assigneeName": r["assignee_name"]}


# ---- filters ----------------------------------------------------------------------------------------------
class Filter(BaseModel):
    frm: dt.datetime | None = None
    to: dt.datetime | None = None
    status: list[str] | None = None
    openOnly: bool = False
    severity: list[int] | None = None
    alarmTypeIds: list[int] | None = None
    deviceIds: list[int] | None = None
    driverId: int | None = None
    assigneeUserId: int | None = None
    kind: str | None = None
    keyword: str | None = None


def _filter(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
            status: list[str] | None = Query(None), openOnly: bool = False, severity: list[int] | None = Query(None),
            alarmTypeIds: list[int] | None = Query(None), deviceIds: list[int] | None = Query(None),
            driverId: int | None = None, assigneeUserId: int | None = None, kind: str | None = None,
            keyword: str | None = None) -> Filter:
    return Filter(frm=frm, to=to, status=status, openOnly=openOnly, severity=severity, alarmTypeIds=alarmTypeIds,
                  deviceIds=deviceIds, driverId=driverId, assigneeUserId=assigneeUserId, kind=kind, keyword=keyword)


def where_clause(tenant_id: int, f: Filter, safety_only: bool = False, default_range=DEFAULT_RANGE,
                 max_range=MAX_RANGE) -> tuple[str, dict]:
    rng = ranges.of(f.frm, f.to, default_range, max_range)
    statuses = list(OPEN) if f.openOnly else f.status
    if statuses and any(s not in OPEN + CLOSED for s in statuses):
        raise ApiException(ErrorCode.INVALID_VALUE, "status must be NEW, ACKNOWLEDGED, IN_PROGRESS, RESOLVED or DISMISSED")
    if f.kind is not None and f.kind not in ("AI", "ROUTINE"):
        raise ApiException(ErrorCode.INVALID_VALUE, "kind must be AI or ROUTINE")
    kw = blank_to_none(f.keyword.strip() if f.keyword else None)
    p: dict[str, Any] = {"t": tenant_id, "f": times.to_db(rng.start), "to": times.to_db(rng.end),
                         "kind": f.kind, "driver": f.driverId, "asg": f.assigneeUserId,
                         "kw": None if kw is None else f"%{kw.lower()}%"}
    w = ["(:t = 0 OR a.tenant_id = :t)", "a.alarm_time >= :f", "a.alarm_time < :to", KIND_FILTER,
         "(:driver IS NULL OR r.id = :driver)", "(:asg IS NULL OR a.assignee_user_id = :asg)",
         "(:kw IS NULL OR LOWER(d.name) LIKE :kw OR d.terminal_no LIKE :kw OR LOWER(t.label) LIKE :kw "
         "OR LOWER(r.name) LIKE :kw OR a.vendor_alarm_id LIKE :kw)"]
    for col, vals, key in (("a.handling_status", statuses, "st"), ("a.severity", f.severity, "sv"),
                           ("a.alarm_type_id", f.alarmTypeIds, "ty"), ("a.device_id", f.deviceIds, "dv")):
        if vals:
            m, ip = in_clause(key, vals)
            w.append(f"{col} IN ({m})"); p.update(ip)
    if safety_only:
        w.append(f"a.alarm_type_id NOT IN ({PASSENGER_COUNT_MISMATCH})")
    p["_from"], p["_to"] = rng.start, rng.end
    return " WHERE " + " AND ".join(w), p


def _sql_params(p: dict) -> dict:
    return {k: v for k, v in p.items() if not k.startswith("_")}


def search_alerts(conn, tenant_id: int, f: Filter, page_no: int, size: int, safety_only: bool = False,
                  default_range=DEFAULT_RANGE, max_range=MAX_RANGE):
    where, p = where_clause(tenant_id, f, safety_only, default_range, max_range)
    base = from_sql(conn.dialect.name) + where
    sp = _sql_params(p)
    total = int(db.scalar(conn, "SELECT COUNT(*)" + base, **sp) or 0)
    rows = db.rows(conn, SELECT + base + " " + db.page_clause(conn.dialect.name, "a.alarm_time DESC, a.id DESC",
                                                              paging.offset(page_no, size), size), **sp)
    return [row_dto(r) for r in rows], total


@router.get("/alerts")
def search(f: Filter = Depends(_filter), pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
           me: AuthPrincipal = Depends(require("alarm.read"))):
    with db.read_only() as c:
        items, total = search_alerts(c, me.tenant_id, f, pageNumber, pageSize)
    return envelope.page(items, total)


# ---- ranking ----------------------------------------------------------------------------------------------
def detections_by_type(conn, tenant_id: int, f: Filter, include_zero: bool):
    where, p = where_clause(tenant_id, f)
    sp = _sql_params(p)
    sp["iz"] = int(include_zero)
    ty_all = not f.alarmTypeIds
    ty_clause = "1 = 1"
    if f.alarmTypeIds:
        m, ip = in_clause("zt", f.alarmTypeIds)
        ty_clause = f"t.id IN ({m})"; sp.update(ip)
    sql = ("WITH agg AS (SELECT a.alarm_type_id, COUNT(*) AS detections, "
           f"SUM(CASE WHEN a.handling_status IN {OPEN_SQL} THEN 1 ELSE 0 END) AS open_count, "
           "SUM(CASE WHEN a.handling_status = 'RESOLVED' THEN 1 ELSE 0 END) AS resolved_count, "
           "SUM(CASE WHEN a.handling_status = 'DISMISSED' THEN 1 ELSE 0 END) AS dismissed_count, "
           "SUM(CASE WHEN a.handling_outcome = 'FALSE_POSITIVE' THEN 1 ELSE 0 END) AS false_positives, "
           "SUM(CASE WHEN a.severity = 1 THEN 1 ELSE 0 END) AS severe_count, COUNT(DISTINCT a.device_id) AS vehicles, "
           "COUNT(DISTINCT r.id) AS drivers, AVG(CAST(a.speed_kmh AS float)) AS avg_speed, "
           "MIN(a.alarm_time) AS first_at, MAX(a.alarm_time) AS last_at" + from_sql(conn.dialect.name) + where +
           " GROUP BY a.alarm_type_id) "
           "SELECT t.id, t.code, t.label, t.category, t.default_severity, COALESCE(g.detections, 0) AS detections, "
           "COALESCE(g.open_count, 0) AS open_count, COALESCE(g.resolved_count, 0) AS resolved_count, "
           "COALESCE(g.dismissed_count, 0) AS dismissed_count, COALESCE(g.false_positives, 0) AS false_positives, "
           "COALESCE(g.severe_count, 0) AS severe_count, COALESCE(g.vehicles, 0) AS vehicles, "
           "COALESCE(g.drivers, 0) AS drivers, g.avg_speed, g.first_at, g.last_at "
           "FROM dbo.alarm_types t LEFT JOIN agg g ON g.alarm_type_id = t.id "
           f"WHERE g.alarm_type_id IS NOT NULL OR (:iz = 1 AND t.is_active = 1 AND {ty_clause} "
           "AND (:kind IS NULL OR (:kind = 'AI' AND t.category IN (1, 2, 4, 5)) OR (:kind = 'ROUTINE' AND t.category = 3))) "
           "ORDER BY COALESCE(g.detections, 0) DESC, g.last_at DESC, t.label, t.id")
    return db.rows(conn, sql, **sp), p["_from"], p["_to"]


@router.get("/alerts/ranking")
def ranking(f: Filter = Depends(_filter), includeZero: bool = False, limit: int | None = Query(None, ge=1, le=500),
            me: AuthPrincipal = Depends(require("alarm.read"))):
    with db.read_only() as c:
        rows, start, end = detections_by_type(c, me.tenant_id, f, includeZero)
    total = sum(int(r["detections"]) for r in rows)
    items, rank, prev = [], 0, -1
    for i, r in enumerate(rows):
        if limit is not None and i >= limit:
            break
        n = int(r["detections"])
        if n != prev:
            rank, prev = i + 1, n
        items.append({"rank": rank, "alarmTypeId": r["id"], "code": r["code"], "alarmName": r["label"],
                      "kind": kind_of(r["category"]), "category": r["category"],
                      "defaultSeverity": r["default_severity"], "detections": n,
                      "percent": 0 if total == 0 else round(n * 1000.0 / total) / 10.0, "open": int(r["open_count"]),
                      "resolved": int(r["resolved_count"]), "dismissed": int(r["dismissed_count"]),
                      "falsePositives": int(r["false_positives"]), "severe": int(r["severe_count"]),
                      "vehicles": int(r["vehicles"]), "drivers": int(r["drivers"]),
                      "avgSpeedKmh": None if r["avg_speed"] is None else int(round(float(r["avg_speed"]))),
                      "firstDetectedAt": _f(r["first_at"]), "lastDetectedAt": _f(r["last_at"])})
    return envelope.ok({"from": times.format_api(start), "to": times.format_api(end), "totalDetections": total,
                        "typesDetected": sum(1 for r in rows if int(r["detections"]) > 0), "items": items})


@router.get("/alerts/ranking/names")
def ranking_names(f: Filter = Depends(_filter), includeZero: bool = False, limit: int | None = Query(None, ge=1, le=500),
                  me: AuthPrincipal = Depends(require("alarm.read"))):
    with db.read_only() as c:
        rows, _, _ = detections_by_type(c, me.tenant_id, f, includeZero)
    return envelope.ok([{"name": r["label"], "count": int(r["detections"])} for r in rows[:limit]])


# ---- single alert -----------------------------------------------------------------------------------------
def load(conn, tenant_id: int, alert_id: int) -> dict:
    r = db.one(conn, SELECT + from_sql(conn.dialect.name) + " WHERE (:t = 0 OR a.tenant_id = :t) AND a.id = :id",
               t=tenant_id, id=alert_id)
    if not r:
        raise ApiException.not_found("Alert")
    return r


def actions(conn, tenant_id: int, alarm_id: int) -> list[dict]:
    rows = db.rows(conn, "SELECT x.id, x.action_type, x.actor_user_id, ua.display_name AS actor_name, x.assignee_user_id, "
                         "ub.display_name AS assignee_name, x.note, x.is_automatic, x.created_at, x.step_no "
                         "FROM dbo.alarm_actions x LEFT JOIN dbo.users ua ON ua.id = x.actor_user_id "
                         "LEFT JOIN dbo.users ub ON ub.id = x.assignee_user_id "
                         "WHERE (:t = 0 OR x.tenant_id = :t) AND x.alarm_id = :id ORDER BY x.created_at, x.id",
                   t=tenant_id, id=alarm_id)
    return [{"id": r["id"], "actionType": r["action_type"], "actorUserId": r["actor_user_id"],
             "actorName": r["actor_name"], "assigneeUserId": r["assignee_user_id"], "assigneeName": r["assignee_name"],
             "note": r["note"], "automatic": bool(r["is_automatic"]), "createdAt": _f(r["created_at"]),
             "stepNo": r["step_no"]} for r in rows]


def evidence(conn, tenant_id: int, alarm_id: int) -> list[dict]:
    rows = db.rows(conn, "SELECT id, alarm_id, media_type, channel, vendor_url, s3_key, status, content_type, size_bytes, "
                         "duration_ms, stored_at, created_at FROM dbo.alarm_media WHERE (:t = 0 OR tenant_id = :t) "
                         "AND alarm_id = :id ORDER BY alarm_id, media_type, id", t=tenant_id, id=alarm_id)
    return [{"id": r["id"], "mediaType": r["media_type"], "channel": r["channel"], "url": media.resolve(r["vendor_url"]),
             "status": r["status"], "contentType": r["content_type"], "sizeBytes": r["size_bytes"],
             "durationMs": r["duration_ms"], "storedAt": _f(r["stored_at"]), "createdAt": _f(r["created_at"])}
            for r in rows]


def detail(conn, tenant_id: int, alert_id: int) -> dict:
    a = load(conn, tenant_id, alert_id)
    return {"alert": row_dto(a), "actions": actions(conn, tenant_id, alert_id),
            "evidence": evidence(conn, tenant_id, alert_id)}


@router.get("/alerts/{aid}")
def get(aid: int, me: AuthPrincipal = Depends(require("alarm.read"))):
    with db.read_only() as c:
        return envelope.ok(detail(c, me.tenant_id, aid))


@router.get("/alerts/{aid}/actions")
def get_actions(aid: int, me: AuthPrincipal = Depends(require("alarm.read"))):
    with db.read_only() as c:
        load(c, me.tenant_id, aid)
        return envelope.listing(actions(c, me.tenant_id, aid))


@router.get("/alerts/{aid}/evidence")
def get_evidence(aid: int, me: AuthPrincipal = Depends(require("alarm.read"))):
    with db.read_only() as c:
        load(c, me.tenant_id, aid)
        return envelope.listing(evidence(c, me.tenant_id, aid))


def for_device(conn, tenant_id: int, device_id: int, frm, to, limit: int) -> list[dict]:
    rows = db.rows(conn, SELECT + from_sql(conn.dialect.name) +
                   " WHERE (:t = 0 OR a.tenant_id = :t) AND a.device_id = :d AND a.alarm_time >= :f AND a.alarm_time < :to "
                   + db.page_clause(conn.dialect.name, "a.alarm_time", 0, limit),
                   t=tenant_id, d=device_id, f=times.to_db(frm), to=times.to_db(to))
    return [row_dto(r) for r in rows]


@router.get("/devices/{did}/event-markers")
def markers(did: int, frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
            me: AuthPrincipal = Depends(require("video.playback", "alarm.read"))):
    with db.read_only() as c:
        devices_repo.require(c, me.tenant_id, did)
        rng = ranges.of(frm, to, dt.timedelta(days=1), dt.timedelta(days=7))
        return envelope.listing(for_device(c, me.tenant_id, did, rng.start, rng.end, 500))


# ---- workflow ---------------------------------------------------------------------------------------------
def transition(conn, tenant_id: int, alarm_id: int, from_statuses, to: str, outcome, handled_by, closing: bool) -> bool:
    m, fp = in_clause("fs", from_statuses)
    n = db.execute(conn, "UPDATE dbo.alarms SET handling_status = :to, "
                         "handling_outcome = CASE WHEN :cl = 1 THEN :oc WHEN :to IN ('NEW','ACKNOWLEDGED','IN_PROGRESS') "
                         "THEN NULL ELSE handling_outcome END, "
                         "handled_by = CASE WHEN :cl = 1 THEN :hb WHEN :to IN ('NEW','ACKNOWLEDGED','IN_PROGRESS') "
                         "THEN NULL ELSE handled_by END, "
                         "handled_at = CASE WHEN :cl = 1 THEN :now WHEN :to IN ('NEW','ACKNOWLEDGED','IN_PROGRESS') "
                         "THEN NULL ELSE handled_at END "
                         f"WHERE (:t = 0 OR tenant_id = :t) AND id = :id AND handling_status IN ({m})",
                   to=to, cl=int(closing), oc=outcome, hb=handled_by, now=times.to_db(times.now()), t=tenant_id,
                   id=alarm_id, **fp)
    return n > 0


def add_action(conn, tenant_id, alarm_id, alarm_time, action_type, actor, assignee, note, step_no=None) -> None:
    db.execute(conn, "INSERT INTO dbo.alarm_actions (tenant_id, alarm_id, alarm_time, action_type, step_no, actor_user_id, "
                     "assignee_user_id, note, is_automatic, created_at) VALUES (:t, :a, :at, :ty, :st, :ac, :as_, :n, 0, :now)",
               t=tenant_id, a=alarm_id, at=alarm_time, ty=action_type, st=step_no, ac=actor, as_=assignee,
               n=(note[:1000] if note else None), now=times.to_db(times.now()))


def _move(me: AuthPrincipal, aid: int, from_, to, outcome, closing, action_type, assignee, note):
    with db.transaction() as c:
        a = load(c, me.tenant_id, aid)
        t = a["tenant_id"]
        if not transition(c, t, aid, from_, to, outcome, me.user_id, closing):
            raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED,
                               f"The alert is {a['handling_status']}; this action needs status " + " or ".join(sorted(from_)))
        add_action(c, t, aid, a["alarm_time"], action_type, me.user_id, assignee, note)
        audit.record(c, t, me.user_id, f"ALERT_{action_type}", "ALARM", aid, {"status": a["handling_status"]},
                     {"status": to})
        return a, envelope.ok(detail(c, t, aid))


class Note(BaseModel):
    note: str | None = Field(None, max_length=1000)


class AssignRequest(BaseModel):
    assigneeUserId: int
    note: str | None = Field(None, max_length=1000)


class ResolveRequest(BaseModel):
    outcome: str
    note: str | None = Field(None, max_length=1000)

    @field_validator("outcome")
    @classmethod
    def _o(cls, v: str) -> str:
        if v not in OUTCOMES:
            raise ValueError("invalid outcome")
        return v


class CommentRequest(BaseModel):
    note: str = Field(min_length=1, max_length=1000)


class StepRequest(BaseModel):
    stepNo: int = Field(ge=1, le=5)
    note: str | None = Field(None, max_length=1000)
    outcome: str | None = None

    @field_validator("outcome")
    @classmethod
    def _o(cls, v):
        if v is not None and v not in OUTCOMES:
            raise ValueError("invalid outcome")
        return v


HANDLE = "alarm.handle"


@router.post("/alerts/{aid}/acknowledge")
def acknowledge(aid: int, body: Note | None = Body(None), me: AuthPrincipal = Depends(require(HANDLE))):
    return _move(me, aid, ("NEW",), "ACKNOWLEDGED", None, False, "ACKNOWLEDGE", None, body.note if body else None)[1]


@router.post("/alerts/{aid}/assign")
def assign(aid: int, body: AssignRequest, me: AuthPrincipal = Depends(require(HANDLE))):
    with db.read_only() as c:
        a0 = load(c, me.tenant_id, aid)
        u = db.one(c, "SELECT id FROM dbo.users WHERE id = :u AND tenant_id = :t AND deleted_at IS NULL AND status = 'ACTIVE'",
                   u=body.assigneeUserId, t=a0["tenant_id"])
    if not u:
        raise ApiException(ErrorCode.INVALID_REFERENCE, "Unknown or inactive assignee")
    a, res = _move(me, aid, OPEN, "IN_PROGRESS", None, False, "ASSIGN", u["id"], body.note)
    with db.transaction() as c:
        notifications.notify(c, a["tenant_id"], u["id"], notifications.TYPE_ALARM, a["severity"],
                             f"Alert assigned: {a['alarm_name']}", f"{a['device_name']} at {_f(a['alarm_time'])}", "ALARM", aid)
    return res


@router.post("/alerts/{aid}/resolve")
def resolve(aid: int, body: ResolveRequest, me: AuthPrincipal = Depends(require(HANDLE))):
    note = f"Outcome: {body.outcome}" if body.note is None else f"Outcome: {body.outcome}. {body.note}"
    return _move(me, aid, OPEN, "RESOLVED", body.outcome, True, "CLOSE", None, note)[1]


@router.post("/alerts/{aid}/dismiss")
def dismiss(aid: int, body: Note | None = Body(None), me: AuthPrincipal = Depends(require(HANDLE))):
    return _move(me, aid, OPEN, "DISMISSED", "FALSE_POSITIVE", True, "FALSE_POSITIVE", None, body.note if body else None)[1]


@router.post("/alerts/{aid}/reopen")
def reopen(aid: int, body: Note | None = Body(None), me: AuthPrincipal = Depends(require(HANDLE))):
    return _move(me, aid, CLOSED, "ACKNOWLEDGED", None, False, "REOPEN", None, body.note if body else None)[1]


@router.post("/alerts/{aid}/comments")
def comment(aid: int, body: CommentRequest, me: AuthPrincipal = Depends(require(HANDLE))):
    with db.transaction() as c:
        a = load(c, me.tenant_id, aid)
        add_action(c, a["tenant_id"], aid, a["alarm_time"], "COMMENT", me.user_id, None, body.note.strip())
        return envelope.ok(detail(c, a["tenant_id"], aid))


# ---- 5-step high-priority flow ----------------------------------------------------------------------------
def last_step(conn, tenant_id: int, alarm_id: int) -> int:
    return int(db.scalar(conn, "SELECT COALESCE(MAX(step_no), 0) FROM dbo.alarm_actions WHERE (:t = 0 OR tenant_id = :t) "
                               "AND alarm_id = :id AND action_type = 'HIGH_PRIORITY_STEP'", t=tenant_id, id=alarm_id) or 0)


def steps_dto(conn, tenant_id: int, aid: int) -> dict:
    a = load(conn, tenant_id, aid)
    done_actions = [x for x in actions(conn, tenant_id, aid) if x["stepNo"] is not None]
    steps = []
    for n, label in enumerate(STEP_LABELS, 1):
        mine = [x for x in done_actions if x["stepNo"] == n]
        steps.append({"stepNo": n, "label": label, "done": bool(mine), "action": mine[-1] if mine else None})
    completed = last_step(conn, tenant_id, aid)
    nxt = None if completed >= len(STEP_LABELS) or a["handling_status"] in CLOSED else completed + 1
    return {"alertId": aid, "handlingStatus": a["handling_status"], "completed": completed, "nextStep": nxt, "steps": steps}


@router.get("/alerts/{aid}/high-priority-steps")
def steps(aid: int, me: AuthPrincipal = Depends(require("alarm.read"))):
    with db.read_only() as c:
        return envelope.ok(steps_dto(c, me.tenant_id, aid))


@router.post("/alerts/{aid}/high-priority-steps")
def step(aid: int, body: StepRequest, me: AuthPrincipal = Depends(require(HANDLE))):
    with db.transaction() as c:
        a = load(c, me.tenant_id, aid)
        t = a["tenant_id"]
        if a["handling_status"] in CLOSED:
            raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, f"The alert is {a['handling_status']}; reopen it first")
        expected = last_step(c, t, aid) + 1
        if body.stepNo != expected:
            raise ApiException(ErrorCode.OPERATION_NOT_ALLOWED, f"The next step is {expected}")
        last = body.stepNo == len(STEP_LABELS)
        if last and body.outcome is None:
            raise ApiException(ErrorCode.INVALID_VALUE, "outcome is required for step 5")
        add_action(c, t, aid, a["alarm_time"], "HIGH_PRIORITY_STEP", me.user_id, None, blank_to_none(body.note),
                   step_no=body.stepNo)
        if body.stepNo == 1 and a["handling_status"] == "NEW":
            transition(c, t, aid, ("NEW",), "ACKNOWLEDGED", None, me.user_id, False)
        elif last:
            transition(c, t, aid, OPEN, "RESOLVED", body.outcome, me.user_id, True)
            add_action(c, t, aid, a["alarm_time"], "CLOSE", me.user_id, None, f"Outcome: {body.outcome}")
        audit.record(c, t, me.user_id, "ALERT_HIGH_PRIORITY_STEP", "ALARM", aid, {"status": a["handling_status"]},
                     {"step": body.stepNo})
        return envelope.ok(steps_dto(c, t, aid))
