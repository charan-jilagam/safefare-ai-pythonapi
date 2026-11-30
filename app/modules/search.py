"""Global search (/api/v1/search?q=): vehicles, drivers, recent alerts, geofences, users."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Query

from .. import db
from ..common import envelope, times
from ..common.errors import ApiException, ErrorCode
from ..security.deps import require
from ..security.principal import AuthPrincipal

router = APIRouter(prefix="/api/v1/search", tags=["search"])
ESC = " ESCAPE '\\'"


def escape(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("[", "\\[")


def _join(*parts) -> str:
    return " | ".join(p for p in parts if p is not None and str(p).strip())


def _top(conn, limit: int, order: str) -> str:
    return " " + db.page_clause(conn.dialect.name, order, 0, limit)


def search(conn, me: AuthPrincipal, q: str, limit: int) -> dict:
    term = (q or "").strip()
    if len(term) < 2:
        raise ApiException(ErrorCode.INVALID_VALUE, "q must have at least 2 characters")
    p = {"t": me.tenant_id, "kw": f"%{escape(term.lower())}%", "since": times.to_db(times.now() - dt.timedelta(days=30))}
    like = lambda *cols: " OR ".join(f"{c} LIKE :kw{ESC}" for c in cols)
    out: dict[str, list] = {}
    rows = db.rows(conn, "SELECT id, name, terminal_no, sim_number, driver_name FROM dbo.devices WHERE (:t = 0 OR tenant_id = :t) "
                         "AND deleted_at IS NULL AND (" + like("LOWER(name)", "terminal_no", "sim_number", "LOWER(driver_name)",
                                                               "LOWER(frame_no)") + ")" + _top(conn, limit, "name, id"), **p)
    out["vehicles"] = [{"type": "VEHICLE", "id": r["id"], "title": r["name"],
                        "subtitle": _join(f"Device {r['terminal_no']}", r["driver_name"]), "time": None} for r in rows]
    if me.has("driver.read"):
        rows = db.rows(conn, "SELECT id, name, phone, licence_no, status FROM dbo.drivers WHERE (:t = 0 OR tenant_id = :t) "
                             "AND deleted_at IS NULL AND (" + like("LOWER(name)", "phone", "LOWER(licence_no)", "LOWER(ic_card_no)",
                                                                   "LOWER(email)") + ")" + _top(conn, limit, "name, id"), **p)
        out["drivers"] = [{"type": "DRIVER", "id": r["id"], "title": r["name"], "subtitle": _join(r["phone"], r["status"]),
                           "time": None} for r in rows]
    if me.has("alarm.read"):
        rows = db.rows(conn, "SELECT a.id, t.label, d.name AS device_name, a.alarm_time, a.handling_status FROM dbo.alarms a "
                             "JOIN dbo.devices d ON d.id = a.device_id JOIN dbo.alarm_types t ON t.id = a.alarm_type_id "
                             "WHERE (:t = 0 OR a.tenant_id = :t) AND a.alarm_time >= :since AND ("
                       + like("LOWER(t.label)", "LOWER(d.name)", "d.terminal_no", "a.vendor_alarm_id")
                       + ")" + _top(conn, limit, "a.alarm_time DESC"), **p)
        out["alerts"] = [{"type": "ALERT", "id": r["id"], "title": r["label"],
                          "subtitle": _join(r["device_name"], r["handling_status"]),
                          "time": times.format_api(times.as_utc(r["alarm_time"]))} for r in rows]
    rows = db.rows(conn, "SELECT id, name, shape_type FROM dbo.geofences WHERE (:t = 0 OR tenant_id = :t) AND deleted_at IS NULL "
                         f"AND LOWER(name) LIKE :kw{ESC}" + _top(conn, limit, "name, id"), **p)
    out["geofences"] = [{"type": "GEOFENCE", "id": r["id"], "title": r["name"], "subtitle": r["shape_type"], "time": None}
                        for r in rows]
    if me.has("user.read"):
        rows = db.rows(conn, "SELECT id, display_name, email, phone, status FROM dbo.users WHERE (:t = 0 OR tenant_id = :t) "
                             "AND deleted_at IS NULL AND (" + like("LOWER(display_name)", "LOWER(email)", "phone") + ")"
                       + _top(conn, limit, "display_name, id"), **p)
        out["users"] = [{"type": "USER", "id": r["id"], "title": r["display_name"],
                         "subtitle": _join(r["email"], r["status"]), "time": None} for r in rows]
    return out


@router.get("")
def search_ep(q: str, limit: int = Query(5, ge=1, le=20), me: AuthPrincipal = Depends(require("device.read"))):
    with db.read_only() as c:
        result = search(c, me, q, limit)
    return envelope.ok(result, total=sum(len(v) for v in result.values()))
