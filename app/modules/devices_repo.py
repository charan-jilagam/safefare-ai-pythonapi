"""Device lookups shared by vendor-backed modules (DeviceRepository / DeviceTargets)."""
from __future__ import annotations

from typing import Iterable

from sqlalchemy.engine import Connection

from .. import db
from ..common.errors import ApiException, ErrorCode


def _in(prefix: str, values: Iterable) -> tuple[str, dict]:
    vals = list(values)
    keys = {f"{prefix}{i}": v for i, v in enumerate(vals)}
    return ", ".join(f":{k}" for k in keys), keys


def find_all_active(conn: Connection, tenant_id: int) -> list[dict]:
    return db.rows(conn, "SELECT * FROM dbo.devices WHERE (:t = 0 OR tenant_id = :t) AND deleted_at IS NULL "
                         "ORDER BY name, id", t=tenant_id)


def find_active_by_ids(conn: Connection, tenant_id: int, ids: Iterable[int]) -> list[dict]:
    marks, params = _in("i", ids)
    if not params:
        return []
    return db.rows(conn, f"SELECT * FROM dbo.devices WHERE (:t = 0 OR tenant_id = :t) AND deleted_at IS NULL "
                         f"AND id IN ({marks}) ORDER BY name, id", t=tenant_id, **params)


def find_active_by_terminals(conn: Connection, tenant_id: int, terminals: Iterable[str]) -> list[dict]:
    marks, params = _in("n", terminals)
    if not params:
        return []
    return db.rows(conn, f"SELECT * FROM dbo.devices WHERE (:t = 0 OR tenant_id = :t) AND deleted_at IS NULL "
                         f"AND terminal_no IN ({marks})", t=tenant_id, **params)


def linked(devices: list[dict]) -> list[dict]:
    """Devices the vendor knows (they have a terminal number)."""
    return [d for d in devices if d.get("terminal_no") and d["terminal_no"].strip()]


def resolve(conn: Connection, tenant_id: int, device_ids: Iterable[int] | None, max_: int,
            all_if_empty: bool = False) -> list[dict]:
    ids = list(dict.fromkeys(device_ids or []))
    if not ids:
        if not all_if_empty:
            raise ApiException(ErrorCode.INVALID_VALUE, "deviceIds is required")
        all_ = find_all_active(conn, tenant_id)
        if len(all_) > max_:
            raise ApiException(ErrorCode.INVALID_VALUE, f"Select at most {max_} devices (deviceIds)")
        return all_
    if len(ids) > max_:
        raise ApiException(ErrorCode.INVALID_VALUE, f"At most {max_} devices per request")
    found = find_active_by_ids(conn, tenant_id, ids)
    if len(found) != len(ids):
        raise ApiException.not_found("Device")
    return found


def require(conn: Connection, tenant_id: int, device_id: int) -> dict:
    found = find_active_by_ids(conn, tenant_id, [device_id])
    if not found:
        raise ApiException.not_found("Device")
    return found[0]
