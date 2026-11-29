"""Read-only audit trail of the caller's tenant (/api/v1/audit-logs, audit.read)."""
from __future__ import annotations

import datetime as dt
import json

from fastapi import APIRouter, Depends, Query

from .. import db
from ..common import envelope, paging, ranges, times
from ..common.util import blank_to_none
from ..security.deps import require
from ..security.principal import AuthPrincipal

router = APIRouter(prefix="/api/v1/audit-logs", tags=["audit"])


def _json(s):
    if s is None or not str(s).strip():
        return None
    try:
        return json.loads(s)
    except ValueError:
        return s


def _escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("")
def list_audit(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
               actorUserId: int | None = None, action: str | None = Query(None, max_length=60),
               entityType: str | None = Query(None, max_length=40), entityId: str | None = Query(None, max_length=60),
               pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
               me: AuthPrincipal = Depends(require("audit.read"))):
    rng = ranges.of(frm, to, dt.timedelta(days=7), dt.timedelta(days=92))
    act = blank_to_none(action.strip() if action else None)
    where = (" WHERE (:t = 0 OR a.tenant_id = :t) AND a.occurred_at >= :f AND a.occurred_at < :to "
             "AND (:actor IS NULL OR a.actor_user_id = :actor) AND (:act IS NULL OR a.action LIKE :act ESCAPE '\\') "
             "AND (:et IS NULL OR a.entity_type = :et) AND (:eid IS NULL OR a.entity_id = :eid)")
    p = {"t": me.tenant_id, "f": times.to_db(rng.start), "to": times.to_db(rng.end), "actor": actorUserId,
         "act": None if act is None else _escape(act) + "%", "et": blank_to_none(entityType),
         "eid": blank_to_none(entityId)}
    with db.read_only() as c:
        total = int(db.scalar(c, "SELECT COUNT(*) FROM dbo.audit_log a" + where, **p) or 0)
        rows = db.rows(c, "SELECT a.id, a.actor_user_id, u.display_name AS actor_name, a.action, a.entity_type, a.entity_id, "
                          "a.before_data, a.after_data, a.ip_address, a.request_id, a.occurred_at "
                          "FROM dbo.audit_log a LEFT JOIN dbo.users u ON u.id = a.actor_user_id" + where + " "
                       + db.page_clause(c.dialect.name, "a.occurred_at DESC, a.id DESC", paging.offset(pageNumber, pageSize),
                                        pageSize), **p)
    return envelope.page([{
        "id": r["id"], "actorUserId": r["actor_user_id"], "actorName": r["actor_name"], "action": r["action"],
        "entityType": r["entity_type"], "entityId": r["entity_id"], "before": _json(r["before_data"]),
        "after": _json(r["after_data"]), "ipAddress": r["ip_address"], "requestId": r["request_id"],
        "occurredAt": times.format_api(times.as_utc(r["occurred_at"]))} for r in rows], total)
