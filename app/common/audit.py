from __future__ import annotations

import json
import logging
from contextvars import ContextVar
from typing import Any

from sqlalchemy.engine import Connection

from .. import db
from . import times
from .envelope import _jsonable

log = logging.getLogger(__name__)
request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
client_var: ContextVar[dict] = ContextVar("client", default={})


def _json(v: Any) -> str | None:
    if v is None:
        return None
    try:
        return json.dumps(_jsonable(v), ensure_ascii=False)
    except (TypeError, ValueError):
        return None


def record(conn: Connection, tenant_id: int | None, actor_user_id: int | None, action: str, entity_type: str | None,
           entity_id: Any, before: Any = None, after: Any = None) -> None:
    """Append to dbo.audit_log inside the caller's transaction. An all-tenant read (tenant 0) is not about a tenant."""
    c = client_var.get()
    if tenant_id == 0:
        tenant_id = None
    ua = (c.get("user_agent") or None)
    db.execute(conn, "INSERT INTO dbo.audit_log (tenant_id, actor_user_id, action, entity_type, entity_id, before_data, "
                     "after_data, ip_address, user_agent, request_id, occurred_at) VALUES (:t, :a, :act, :et, :eid, :b, "
                     ":af, :ip, :ua, :rid, :at)",
               t=tenant_id, a=actor_user_id, act=action, et=entity_type,
               eid=None if entity_id is None else str(entity_id), b=_json(before), af=_json(after),
               ip=c.get("ip"), ua=ua[:300] if ua else None, rid=request_id_var.get(), at=times.to_db(times.now()))
