"""dbo.device_latest_state / dbo.device_positions writers and readers (TelemetryRepository)."""
from __future__ import annotations

import datetime as dt
from typing import Any, Iterable

from sqlalchemy.engine import Connection

from .. import db
from ..common import times
from .devices_repo import _in


def upsert_latest(conn: Connection, r: dict[str, Any]) -> None:
    p = {**r, "device_time": times.to_db(r.get("device_time")), "now": times.to_db(times.now())}
    if conn.dialect.name == "mssql":
        db.execute(conn, """
            MERGE dbo.device_latest_state WITH (HOLDLOCK) AS t
            USING (SELECT :device_id AS device_id) AS s ON t.device_id = s.device_id
            WHEN MATCHED THEN UPDATE SET
                device_time = COALESCE(:device_time, t.device_time), received_at = :now,
                lat = COALESCE(:lat, t.lat), lon = COALESCE(:lon, t.lon),
                speed_kmh = :speed_kmh, direction_deg = :direction_deg, altitude_m = :altitude_m,
                mileage_km = COALESCE(:mileage_km, t.mileage_km), status_code = :status_code,
                position_mode = :position_mode, battery_pct = :battery_pct, gsm_signal = :gsm_signal,
                network_type = :network_type, sensors = :sensors, active_alarm = :active_alarm,
                video_capable = :video_capable, updated_at = :now
            WHEN NOT MATCHED THEN INSERT
                (device_id, tenant_id, device_time, lat, lon, speed_kmh, direction_deg, altitude_m, mileage_km,
                 status_code, position_mode, battery_pct, gsm_signal, network_type, sensors, active_alarm, video_capable)
            VALUES (:device_id, :tenant_id, :device_time, :lat, :lon, :speed_kmh, :direction_deg, :altitude_m,
                    :mileage_km, :status_code, :position_mode, :battery_pct, :gsm_signal, :network_type, :sensors,
                    :active_alarm, :video_capable);""", **p)
        return
    n = db.execute(conn, """UPDATE dbo.device_latest_state SET device_time = COALESCE(:device_time, device_time),
        received_at = :now, lat = COALESCE(:lat, lat), lon = COALESCE(:lon, lon), speed_kmh = :speed_kmh,
        direction_deg = :direction_deg, altitude_m = :altitude_m, mileage_km = COALESCE(:mileage_km, mileage_km),
        status_code = :status_code, position_mode = :position_mode, battery_pct = :battery_pct, gsm_signal = :gsm_signal,
        network_type = :network_type, sensors = :sensors, active_alarm = :active_alarm, video_capable = :video_capable,
        updated_at = :now WHERE device_id = :device_id""", **p)
    if not n:
        db.execute(conn, """INSERT INTO dbo.device_latest_state (device_id, tenant_id, device_time, received_at, lat, lon,
            speed_kmh, direction_deg, altitude_m, mileage_km, status_code, position_mode, battery_pct, gsm_signal,
            network_type, sensors, active_alarm, video_capable, updated_at) VALUES (:device_id, :tenant_id,
            :device_time, :now, :lat, :lon, :speed_kmh, :direction_deg, :altitude_m, :mileage_km, :status_code,
            :position_mode, :battery_pct, :gsm_signal, :network_type, :sensors, :active_alarm, :video_capable, :now)""",
                   **p)


def insert_position(conn: Connection, p: dict[str, Any]) -> int:
    """Idempotent on (device_id, device_time)."""
    q = {**p, "device_time": times.to_db(p["device_time"]), "now": times.to_db(times.now())}
    return db.execute(conn, """INSERT INTO dbo.device_positions (tenant_id, device_id, device_time, received_at, lat, lon,
            speed_kmh, direction_deg, altitude_m, mileage_km, run_state, position_state, battery_pct, is_backfill, extra)
        SELECT :tenant_id, :device_id, :device_time, :now, :lat, :lon, :speed_kmh, :direction_deg, :altitude_m,
               :mileage_km, :run_state, :position_state, :battery_pct, :is_backfill, :extra
        WHERE NOT EXISTS (SELECT 1 FROM dbo.device_positions WHERE device_id = :device_id AND device_time = :device_time)""",
                      **q)


def latest(conn: Connection, tenant_id: int, device_ids: Iterable[int]) -> list[dict]:
    marks, params = _in("i", device_ids)
    if not params:
        return []
    return db.rows(conn, f"""SELECT d.id, d.vendor_vehicle_id, d.name, d.terminal_no, s.tenant_id, s.device_time,
            s.received_at, s.lat, s.lon, s.speed_kmh, s.direction_deg, s.altitude_m, s.mileage_km, s.status_code,
            s.position_mode, s.battery_pct, s.gsm_signal, s.network_type, s.sensors, s.active_alarm, s.video_capable
        FROM dbo.devices d JOIN dbo.device_latest_state s ON s.device_id = d.id AND s.tenant_id = d.tenant_id
        WHERE (:t = 0 OR d.tenant_id = :t) AND d.deleted_at IS NULL AND d.id IN ({marks}) ORDER BY d.name, d.id""",
                   t=tenant_id, **params)


def positions(conn: Connection, tenant_id: int, device_id: int, frm: dt.datetime, to: dt.datetime, limit: int) -> list[dict]:
    top = f"TOP ({int(limit)}) " if conn.dialect.name == "mssql" else ""
    lim = "" if top else f" LIMIT {int(limit)}"
    return db.rows(conn, f"""SELECT {top}tenant_id, device_id, device_time, lat, lon, speed_kmh, direction_deg, altitude_m,
            mileage_km, run_state, position_state, battery_pct, is_backfill, extra FROM dbo.device_positions
        WHERE (:t = 0 OR tenant_id = :t) AND device_id = :d AND device_time BETWEEN :f AND :to
        ORDER BY device_time{lim}""", t=tenant_id, d=device_id, f=times.to_db(frm), to=times.to_db(to))
