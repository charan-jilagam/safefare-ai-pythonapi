"""Safety analytics (/api/v1/safety/*, /api/v1/drivers/{id}/safety-*): heatmap, false positives, analytics, scores.

Reads dbo.alarms (without the passenger-count-mismatch type, which is not a safety event). Dialect-specific date maths is
isolated in the small helpers below so the same queries run on SQL Server and on the SQLite test stand-in."""
from __future__ import annotations

import datetime as dt
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends, Query

from .. import db
from ..common import envelope, paging, ranges, times
from ..common.errors import ApiException
from ..security.deps import require
from ..security.principal import AuthPrincipal
from . import alerts

router = APIRouter(prefix="/api/v1", tags=["safety"])
DEFAULT_RANGE, MAX_RANGE = dt.timedelta(days=30), dt.timedelta(days=366)
MAX_CELLS = 2000
MIN_DISTANCE = Decimal(100)
SAFETY_ONLY = f" AND a.alarm_type_id NOT IN ({alerts.PASSENGER_COUNT_MISMATCH})"
PENALTY = "CASE a.severity WHEN 1 THEN 10 WHEN 2 THEN 5 WHEN 3 THEN 2 ELSE 1 END"
SEVERITY_LABELS = {1: "Severe", 2: "Moderate", 3: "General"}


def _f(v):
    return None if v is None else times.format_api(times.as_utc(v))


def _dec(v, default=None):
    return default if v is None else Decimal(str(v))


def _d(conn, mssql: str, other: str) -> str:
    return mssql if conn.dialect.name == "mssql" else other


def _top(conn, n: int, order_by: str) -> str:
    """Trailing 'top n' clause (ORDER BY ... included) for a grouped query."""
    return " " + db.page_clause(conn.dialect.name, order_by, 0, n)


def _range(frm, to):
    return ranges.of(frm, to, DEFAULT_RANGE, MAX_RANGE)


def _p(tenant_id: int, rng) -> dict:
    return {"t": tenant_id, "f": times.to_db(rng.start), "to": times.to_db(rng.end)}


def _i(v) -> int:
    return int(v or 0)


# ---- scores -----------------------------------------------------------------------------------------------------
def score_value(penalty: int, distance_km) -> Decimal:
    km = MIN_DISTANCE if distance_km is None or distance_km < MIN_DISTANCE else distance_km
    deduction = (Decimal(penalty) * 100 / km).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    s = Decimal(100) - deduction
    return Decimal("0.0") if s < 0 else s.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def grade(score: Decimal) -> str:
    s = float(score)
    return "A" if s >= 90 else "B" if s >= 75 else "C" if s >= 60 else "D"


def score_dto(r: dict) -> dict:
    penalty, km = _i(r["penalty"]), _dec(r["km"])
    s = score_value(penalty, km)
    return {"id": r["id"], "name": r["name"], "alarmCount": _i(r["n"]), "severeCount": _i(r["severe"]),
            "penaltyPoints": penalty, "distanceKm": km if km is not None else Decimal(0), "tripCount": _i(r["trips"]),
            "score": s, "grade": grade(s)}


def _sorted_scores(rows: list[dict]) -> list[dict]:
    return sorted(map(score_dto, rows), key=lambda x: (x["score"], (x["name"] or "").lower()))


def vehicle_scores_rows(conn, tenant_id: int, rng) -> list[dict]:
    return db.rows(conn, f"""WITH ax AS (SELECT a.device_id AS k, COUNT(*) AS n, SUM(CASE WHEN a.severity = 1 THEN 1 ELSE 0 END) AS severe,
                SUM({PENALTY}) AS penalty FROM dbo.alarms a WHERE (:t = 0 OR a.tenant_id = :t) AND a.alarm_time >= :f
                AND a.alarm_time < :to{SAFETY_ONLY} GROUP BY a.device_id),
             tx AS (SELECT device_id AS k, SUM(distance_km) AS km, COUNT(*) AS trips FROM dbo.trips
                WHERE (:t = 0 OR tenant_id = :t) AND start_time >= :f AND start_time < :to GROUP BY device_id)
        SELECT d.id, d.name, ax.n, ax.severe, ax.penalty, tx.km, tx.trips FROM dbo.devices d
        LEFT JOIN ax ON ax.k = d.id LEFT JOIN tx ON tx.k = d.id
        WHERE (:t = 0 OR d.tenant_id = :t) AND d.deleted_at IS NULL""", **_p(tenant_id, rng))


def driver_scores_rows(conn, tenant_id: int, rng, driver_id: int | None) -> list[dict]:
    frm = alerts.from_sql(conn.dialect.name)
    p = _p(tenant_id, rng)
    if driver_id is not None:
        p["dr"] = driver_id
    return db.rows(conn, f"""WITH ax AS (SELECT r.id AS k, COUNT(*) AS n, SUM(CASE WHEN a.severity = 1 THEN 1 ELSE 0 END) AS severe,
                SUM({PENALTY}) AS penalty {frm} WHERE (:t = 0 OR a.tenant_id = :t) AND a.alarm_time >= :f
                AND a.alarm_time < :to AND r.id IS NOT NULL{SAFETY_ONLY} GROUP BY r.id),
             tx AS (SELECT driver_id AS k, SUM(distance_km) AS km, COUNT(*) AS trips FROM dbo.trips
                WHERE (:t = 0 OR tenant_id = :t) AND start_time >= :f AND start_time < :to AND driver_id IS NOT NULL
                GROUP BY driver_id)
        SELECT dr.id, dr.name, ax.n, ax.severe, ax.penalty, tx.km, tx.trips FROM dbo.drivers dr
        LEFT JOIN ax ON ax.k = dr.id LEFT JOIN tx ON tx.k = dr.id
        WHERE (:t = 0 OR dr.tenant_id = :t) AND dr.deleted_at IS NULL"""
        + (" AND dr.id = :dr" if driver_id is not None else " AND dr.status = 'ACTIVE'"), **p)


def driver_score(conn, tenant_id: int, driver_id: int, frm, to) -> dict:
    rng = _range(frm, to)
    rows = driver_scores_rows(conn, tenant_id, rng, driver_id)
    if not rows:
        raise ApiException.not_found("Driver")
    by_type = db.rows(conn, "SELECT a.alarm_type_id, t.label, COUNT(*) AS n" + alerts.from_sql(conn.dialect.name)
                      + " WHERE (:t = 0 OR a.tenant_id = :t) AND a.alarm_time >= :f AND a.alarm_time < :to AND r.id = :dr"
                      + SAFETY_ONLY + " GROUP BY a.alarm_type_id, t.label ORDER BY n DESC",
                      **_p(tenant_id, rng), dr=driver_id)
    return {"from": _f(rng.start), "to": _f(rng.end), "score": score_dto(rows[0]),
            "byType": [{"key": str(r["alarm_type_id"]), "label": r["label"], "count": _i(r["n"])} for r in by_type]}


def driver_events(conn, tenant_id: int, driver_id: int, frm, to, page_number: int, page_size: int):
    f = alerts.Filter(frm=frm, to=to, driverId=driver_id)
    return alerts.search_alerts(conn, tenant_id, f, page_number, page_size, safety_only=True,
                                default_range=DEFAULT_RANGE, max_range=MAX_RANGE)


# ---- analytics --------------------------------------------------------------------------------------------------
def analytics(conn, tenant_id: int, frm, to) -> dict:
    rng = _range(frm, to)
    p = _p(tenant_id, rng)
    base = (alerts.from_sql(conn.dialect.name) + " WHERE (:t = 0 OR a.tenant_id = :t) AND a.alarm_time >= :f "
            "AND a.alarm_time < :to" + SAFETY_ONLY)
    secs = _d(conn, "CAST(DATEDIFF(SECOND, a.alarm_time, a.handled_at) AS float)",
              "((julianday(a.handled_at) - julianday(a.alarm_time)) * 86400.0)")
    t = db.one(conn, f"""SELECT COUNT(*) AS total, SUM(CASE WHEN a.handling_status IN {alerts.OPEN_SQL} THEN 1 ELSE 0 END) AS open_count,
            SUM(CASE WHEN a.handling_status = 'RESOLVED' THEN 1 ELSE 0 END) AS resolved,
            SUM(CASE WHEN a.handling_status = 'DISMISSED' THEN 1 ELSE 0 END) AS dismissed,
            SUM(CASE WHEN t.category = 3 THEN 0 ELSE 1 END) AS ai, SUM(CASE WHEN t.category = 3 THEN 1 ELSE 0 END) AS routine,
            SUM(CASE WHEN a.severity = 1 THEN 1 ELSE 0 END) AS severe,
            AVG(CASE WHEN a.handled_at IS NOT NULL THEN {secs} / 60 END) AS avg_resolution""" + base, **p)
    avg = None if t["avg_resolution"] is None else round(float(t["avg_resolution"]) * 10) / 10.0
    totals = {"total": _i(t["total"]), "open": _i(t["open_count"]), "resolved": _i(t["resolved"]),
              "dismissed": _i(t["dismissed"]), "ai": _i(t["ai"]), "routine": _i(t["routine"]), "severe": _i(t["severe"]),
              "avgResolutionMinutes": avg}
    by_sev = [{"key": str(r["severity"]), "label": SEVERITY_LABELS.get(r["severity"], "Notice"), "count": _i(r["n"])}
              for r in db.rows(conn, "SELECT a.severity, COUNT(*) AS n" + base + " GROUP BY a.severity ORDER BY a.severity", **p)]
    by_type = [{"key": str(r["alarm_type_id"]), "label": r["label"], "count": _i(r["n"])} for r in db.rows(
        conn, "SELECT a.alarm_type_id, t.label, COUNT(*) AS n" + base + " GROUP BY a.alarm_type_id, t.label"
        + _top(conn, 10, "n DESC"), **p)]
    day = _d(conn, "CAST(a.alarm_time AS date)", "date(a.alarm_time)")
    by_day = [{"day": r["day"] if isinstance(r["day"], dt.date) and not isinstance(r["day"], dt.datetime)
               else dt.date.fromisoformat(str(r["day"])[:10]), "count": _i(r["n"]), "severe": _i(r["severe"])}
              for r in db.rows(conn, f"SELECT {day} AS day, COUNT(*) AS n, SUM(CASE WHEN a.severity = 1 THEN 1 ELSE 0 END) "
                                     f"AS severe{base} GROUP BY {day} ORDER BY day", **p)]
    hour = _d(conn, "DATEPART(HOUR, a.alarm_time)", "CAST(strftime('%H', a.alarm_time) AS INTEGER)")
    by_hour = [{"key": str(int(r["h"])), "label": f"{int(r['h']):02d}:00", "count": _i(r["n"])}
               for r in db.rows(conn, f"SELECT {hour} AS h, COUNT(*) AS n{base} GROUP BY {hour} ORDER BY h", **p)]

    def ranked(r):
        return {"id": r["k"], "name": r["name"], "count": _i(r["n"]), "penaltyPoints": _i(r["penalty"])}
    top_v = [ranked(r) for r in db.rows(conn, f"SELECT a.device_id AS k, d.name, COUNT(*) AS n, SUM({PENALTY}) AS penalty{base} "
                                              "GROUP BY a.device_id, d.name" + _top(conn, 5, "penalty DESC, n DESC"), **p)]
    top_d = [ranked(r) for r in db.rows(conn, f"SELECT r.id AS k, r.name, COUNT(*) AS n, SUM({PENALTY}) AS penalty{base} "
                                              "AND r.id IS NOT NULL GROUP BY r.id, r.name"
                                        + _top(conn, 5, "penalty DESC, n DESC"), **p)]
    return {"from": _f(rng.start), "to": _f(rng.end), "totals": totals, "bySeverity": by_sev, "byType": by_type,
            "byDay": by_day, "byHour": by_hour, "topVehicles": top_v, "topDrivers": top_d}


# ---- heatmap + false positives ----------------------------------------------------------------------------------
def _floor(conn, expr: str) -> str:
    if conn.dialect.name == "mssql":
        return f"FLOOR({expr})"
    return f"(CAST({expr} AS INTEGER) - CASE WHEN ({expr}) < CAST({expr} AS INTEGER) THEN 1 ELSE 0 END)"


def heatmap(conn, tenant_id: int, frm, to, cell: float, type_ids, max_sev, south, west, north, east) -> dict:
    rng = _range(frm, to)
    p = {**_p(tenant_id, rng), "cell": cell, "sev": max_sev, "south": south, "west": west, "north": north, "east": east}
    types = ""
    if type_ids:
        marks, tp = ", ".join(f":ty{i}" for i in range(len(type_ids))), {f"ty{i}": v for i, v in enumerate(type_ids)}
        types, p = f" AND a.alarm_type_id IN ({marks})", {**p, **tp}
    sql = (f"SELECT g.gy, g.gx, COUNT(*) AS n, SUM(CASE WHEN g.severity <= 2 THEN 1 ELSE 0 END) AS severe FROM "
           f"(SELECT {_floor(conn, 'a.lat / :cell')} AS gy, {_floor(conn, 'a.lon / :cell')} AS gx, a.severity "
           "FROM dbo.alarms a WHERE (:t = 0 OR a.tenant_id = :t) AND a.alarm_time >= :f AND a.alarm_time < :to "
           "AND a.lat IS NOT NULL AND a.lon IS NOT NULL AND NOT (a.lat = 0 AND a.lon = 0)" + SAFETY_ONLY + types +
           " AND (:sev IS NULL OR a.severity <= :sev) AND (:south IS NULL OR a.lat >= :south) "
           "AND (:north IS NULL OR a.lat <= :north) AND (:west IS NULL OR a.lon >= :west) "
           "AND (:east IS NULL OR a.lon <= :east)) g GROUP BY g.gy, g.gx" + _top(conn, MAX_CELLS + 1, "COUNT(*) DESC"))
    cells = [{"lat": round((float(r["gy"]) + 0.5) * cell, 6), "lon": round((float(r["gx"]) + 0.5) * cell, 6),
              "count": _i(r["n"]), "severeCount": _i(r["severe"])} for r in db.rows(conn, sql, **p)]
    truncated = len(cells) > MAX_CELLS
    shown = cells[:MAX_CELLS]
    return {"from": _f(rng.start), "to": _f(rng.end), "cellDegrees": cell, "alarmCount": sum(c["count"] for c in shown),
            "truncated": truncated, "cells": shown}


def _rate(fp: int, handled: int):
    return None if handled == 0 else round(fp * 1000.0 / handled) / 1000.0


def false_positives(conn, tenant_id: int, frm, to) -> dict:
    rng = _range(frm, to)
    p = _p(tenant_id, rng)
    counts = ("COUNT(*) AS total, SUM(CASE WHEN a.handling_status IN ('RESOLVED','DISMISSED') THEN 1 ELSE 0 END) AS handled, "
              "SUM(CASE WHEN a.handling_outcome = 'FALSE_POSITIVE' THEN 1 ELSE 0 END) AS fp")
    where = " WHERE (:t = 0 OR a.tenant_id = :t) AND a.alarm_time >= :f AND a.alarm_time < :to" + SAFETY_ONLY
    order = "SUM(CASE WHEN a.handling_outcome = 'FALSE_POSITIVE' THEN 1 ELSE 0 END) DESC, COUNT(*) DESC"
    totals = db.one(conn, f"SELECT {counts} FROM dbo.alarms a{where}", **p)

    def fp_row(r):
        h, f = _i(r["handled"]), _i(r["fp"])
        return {"id": r["id"], "name": r["name"], "terminalNo": r["terminal_no"], "total": _i(r["total"]), "handled": h,
                "falsePositives": f, "falsePositiveRate": _rate(f, h)}
    by_type = [fp_row(r) for r in db.rows(
        conn, f"SELECT t.id, t.label AS name, NULL AS terminal_no, {counts} FROM dbo.alarms a "
              f"JOIN dbo.alarm_types t ON t.id = a.alarm_type_id{where} GROUP BY t.id, t.label"
              + _top(conn, 50, order), **p)]
    by_dev = [fp_row(r) for r in db.rows(
        conn, f"SELECT d.id, d.name, d.terminal_no, {counts} FROM dbo.alarms a JOIN dbo.devices d ON d.id = a.device_id"
              f"{where} GROUP BY d.id, d.name, d.terminal_no" + _top(conn, 50, order), **p)]
    h, f = _i(totals["handled"]), _i(totals["fp"])
    return {"from": _f(rng.start), "to": _f(rng.end), "total": _i(totals["total"]), "handled": h, "falsePositives": f,
            "falsePositiveRate": _rate(f, h), "byAlarmType": by_type, "byDevice": by_dev}


# ---- endpoints --------------------------------------------------------------------------------------------------
READ = "alarm.read"


@router.get("/safety/heatmap")
def heatmap_ep(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
               cellDegrees: float = Query(0.01, ge=0.001, le=1), alarmTypeIds: list[int] | None = Query(None),
               maxSeverity: int | None = Query(None, ge=1, le=4), south: float | None = None, west: float | None = None,
               north: float | None = None, east: float | None = None, me: AuthPrincipal = Depends(require(READ))):
    with db.read_only() as c:
        return envelope.ok(heatmap(c, me.tenant_id, frm, to, cellDegrees, alarmTypeIds, maxSeverity, south, west, north, east))


@router.get("/safety/false-positives")
def false_positives_ep(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
                       me: AuthPrincipal = Depends(require(READ))):
    with db.read_only() as c:
        return envelope.ok(false_positives(c, me.tenant_id, frm, to))


@router.get("/safety/analytics")
def analytics_ep(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
                 me: AuthPrincipal = Depends(require(READ))):
    with db.read_only() as c:
        return envelope.ok(analytics(c, me.tenant_id, frm, to))


@router.get("/safety/scores/vehicles")
def vehicle_scores(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
                   pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
                   me: AuthPrincipal = Depends(require(READ))):
    rng = _range(frm, to)
    with db.read_only() as c:
        items, total = paging.slice_list(_sorted_scores(vehicle_scores_rows(c, me.tenant_id, rng)), pageNumber, pageSize)
    return envelope.page(items, total)


@router.get("/safety/scores/drivers")
def driver_scores(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
                  pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
                  me: AuthPrincipal = Depends(require(READ))):
    rng = _range(frm, to)
    with db.read_only() as c:
        items, total = paging.slice_list(_sorted_scores(driver_scores_rows(c, me.tenant_id, rng, None)), pageNumber, pageSize)
    return envelope.page(items, total)


@router.get("/drivers/{did}/safety-score")
def driver_score_ep(did: int, frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
                    me: AuthPrincipal = Depends(require(READ))):
    with db.read_only() as c:
        return envelope.ok(driver_score(c, me.tenant_id, did, frm, to))


@router.get("/drivers/{did}/safety-events")
def driver_events_ep(did: int, frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
                     pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
                     me: AuthPrincipal = Depends(require(READ))):
    with db.read_only() as c:
        items, total = driver_events(c, me.tenant_id, did, frm, to, pageNumber, pageSize)
    return envelope.page(items, total)
