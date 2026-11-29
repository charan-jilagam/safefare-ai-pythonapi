"""SQLite stand-in for SQL Server: ATTACH ':memory:' AS dbo makes 'dbo.table' resolve. Only the tables a test needs
are created, with the same column names as the Flyway migrations."""
import base64
import os

os.environ.setdefault("FLEET_JWT_SECRET", base64.b64encode(b"k" * 48).decode())
os.environ["SAFEFARE_DB_URL"] = "sqlite://"
os.environ["BSJ_API_KEY"] = "test-key"
os.environ["FLEET_POLLING_ENABLED"] = "false"
os.environ["FLEET_VENDOR_BASE_URL"] = "https://vendor.test/api/"

import pytest
from sqlalchemy import text

from app import db
from app.config import get_settings
from app.security.permissions import resolver

get_settings.cache_clear()

DDL = """
CREATE TABLE dbo.tenants (id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, name TEXT, status TEXT DEFAULT 'ACTIVE',
  s3_prefix TEXT, timezone TEXT DEFAULT 'UTC', created_at TIMESTAMP, updated_at TIMESTAMP);
CREATE TABLE dbo.roles (role_id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, description TEXT);
CREATE TABLE dbo.permissions (code TEXT PRIMARY KEY, description TEXT, scope TEXT);
CREATE TABLE dbo.role_permissions (tenant_id INTEGER, role_id INTEGER, permission_code TEXT);
CREATE TABLE dbo.users (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, parent_user_id INTEGER, email TEXT,
  phone TEXT, display_name TEXT, password_hash TEXT, role_id INTEGER, vendor_user_id INTEGER, status TEXT DEFAULT 'ACTIVE',
  locale TEXT DEFAULT 'en', timezone TEXT, mfa_enabled INTEGER DEFAULT 0, failed_login_count INTEGER DEFAULT 0,
  locked_until TIMESTAMP, last_login_at TIMESTAMP, created_at TIMESTAMP, updated_at TIMESTAMP, deleted_at TIMESTAMP);
CREATE TABLE dbo.user_refresh_tokens (id TEXT PRIMARY KEY, tenant_id INTEGER, user_id INTEGER, token_hash TEXT UNIQUE,
  issued_at TIMESTAMP, expires_at TIMESTAMP, revoked_at TIMESTAMP, user_agent TEXT, ip_address TEXT);
CREATE TABLE dbo.user_preferences (tenant_id INTEGER, user_id INTEGER PRIMARY KEY, theme TEXT, night_mode_enabled INTEGER,
  night_mode_from TEXT, night_mode_to TEXT, map_cluster_enabled INTEGER, home_modules TEXT, device_info_fields TEXT,
  video_layout TEXT, video_auto_stop_min INTEGER, track_alarm_type_ids TEXT, alarm_popup_close_sec INTEGER,
  alarm_popup_max INTEGER, expiry_reminder_days INTEGER, expiry_reminder_mode TEXT, updated_at TIMESTAMP);
CREATE TABLE dbo.alarm_types (id INTEGER PRIMARY KEY, code TEXT, label TEXT, category INTEGER, default_severity INTEGER DEFAULT 3,
  is_active INTEGER DEFAULT 1, updated_at TIMESTAMP);
CREATE TABLE dbo.notifications (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, user_id INTEGER, type TEXT,
  severity INTEGER, title TEXT, body TEXT, payload TEXT, ref_type TEXT, ref_id TEXT, channel TEXT, delivery TEXT,
  attempts INTEGER DEFAULT 0, created_at TIMESTAMP, sent_at TIMESTAMP, read_at TIMESTAMP);
CREATE TABLE dbo.push_tokens (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, user_id INTEGER, platform TEXT,
  token TEXT, locale TEXT, active INTEGER DEFAULT 1, last_seen_at TIMESTAMP, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE dbo.alarms (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, device_id INTEGER, driver_id INTEGER,
  alarm_type_id INTEGER, vendor_alarm_id TEXT, alarm_time TIMESTAMP, ended_at TIMESTAMP, severity INTEGER DEFAULT 3,
  source INTEGER DEFAULT 1, speed_kmh REAL, lat REAL, lon REAL, address TEXT, duration_seconds INTEGER,
  media_status TEXT DEFAULT 'PENDING', handling_status TEXT DEFAULT 'NEW', handling_outcome TEXT, handled_by INTEGER,
  handled_at TIMESTAMP, rule_id INTEGER, raw_payload TEXT, ingested_at TIMESTAMP);
CREATE TABLE dbo.alarm_media (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, alarm_id INTEGER, alarm_time TIMESTAMP,
  media_type TEXT, channel INTEGER, vendor_url TEXT, s3_bucket TEXT, s3_key TEXT, s3_version_id TEXT, content_type TEXT,
  size_bytes INTEGER, duration_ms INTEGER, checksum_sha256 TEXT, status TEXT, attempts INTEGER DEFAULT 0, last_error TEXT,
  next_attempt_at TIMESTAMP, stored_at TIMESTAMP, created_at TIMESTAMP, updated_at TIMESTAMP);
CREATE TABLE dbo.drivers (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, user_id INTEGER, name TEXT,
  licence_no TEXT, licence_class TEXT, licence_issued_on DATE, licence_expires_on DATE, ic_card_no TEXT, phone TEXT,
  email TEXT, gender TEXT DEFAULT 'U', address TEXT, date_of_birth DATE, emergency_contact_name TEXT,
  emergency_contact_phone TEXT, hired_on DATE, remark TEXT, status TEXT DEFAULT 'ACTIVE', created_at TIMESTAMP,
  updated_at TIMESTAMP, deleted_at TIMESTAMP);
CREATE TABLE dbo.dispatches (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, device_id INTEGER, driver_id INTEGER,
  title TEXT, origin TEXT, destination TEXT, route_notes TEXT, instructions TEXT, reporting_time TIMESTAMP,
  scheduled_start TIMESTAMP, scheduled_end TIMESTAMP, status TEXT, decline_reason TEXT, cancel_reason TEXT,
  responded_at TIMESTAMP, started_at TIMESTAMP, completed_at TIMESTAMP, created_by INTEGER, created_at TIMESTAMP,
  updated_at TIMESTAMP, origin_lat REAL, origin_lon REAL, origin_radius_m INTEGER, destination_lat REAL,
  destination_lon REAL, destination_radius_m INTEGER, driver_started_at TIMESTAMP, system_started_at TIMESTAMP,
  driver_completed_at TIMESTAMP, system_completed_at TIMESTAMP, start_method TEXT, completion_method TEXT,
  gps_status TEXT, gps_checked_at TIMESTAMP);
CREATE TABLE dbo.dispatch_swap_requests (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, dispatch_id INTEGER,
  from_driver_id INTEGER, to_driver_id INTEGER, reason TEXT, status TEXT, requested_by INTEGER, decided_by INTEGER,
  decided_at TIMESTAMP, decision_note TEXT, created_at TIMESTAMP);
CREATE TABLE dbo.driver_leave_requests (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, driver_id INTEGER,
  leave_type TEXT, start_date DATE, end_date DATE, reason TEXT, status TEXT, requested_by INTEGER, decided_by INTEGER,
  decided_at TIMESTAMP, decision_note TEXT, created_at TIMESTAMP, updated_at TIMESTAMP);
CREATE TABLE dbo.driver_shifts (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, driver_id INTEGER, device_id INTEGER,
  started_at TIMESTAMP, ended_at TIMESTAMP, start_lat REAL, start_lon REAL, end_lat REAL, end_lon REAL,
  start_odometer_km NUMERIC, end_odometer_km NUMERIC, note TEXT);
CREATE TABLE dbo.driver_checklists (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, driver_id INTEGER, device_id INTEGER,
  dispatch_id INTEGER, shift_id INTEGER, items TEXT, all_passed INTEGER, failed_count INTEGER, note TEXT,
  submitted_at TIMESTAMP);
CREATE TABLE dbo.device_driver_assignments (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, device_id INTEGER,
  driver_id INTEGER, assigned_from TIMESTAMP, assigned_to TIMESTAMP, source TEXT, created_at TIMESTAMP);
CREATE TABLE dbo.alarm_actions (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, alarm_id INTEGER, alarm_time TIMESTAMP,
  action_type TEXT, step_no INTEGER, actor_user_id INTEGER, assignee_user_id INTEGER, note TEXT, command_id INTEGER,
  is_automatic INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE dbo.geofences (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, vendor_path_id INTEGER, name TEXT,
  shape_type TEXT, color TEXT, area_type INTEGER, enabled INTEGER DEFAULT 1, created_by INTEGER, created_at TIMESTAMP,
  updated_at TIMESTAMP, deleted_at TIMESTAMP, rule_types TEXT, rule_param INTEGER, max_speed INTEGER, param_text TEXT,
  select_type INTEGER, select_ids TEXT, threshold INTEGER, issued TEXT, is_global INTEGER, vendor_user_id INTEGER,
  synced_at TIMESTAMP);
CREATE TABLE dbo.geofence_points (geofence_id INTEGER, seq INTEGER, lon REAL, lat REAL);
CREATE TABLE dbo.geofence_bindings (geofence_id INTEGER, target_type TEXT, target_id INTEGER);
CREATE TABLE dbo.geofence_events (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, geofence_id INTEGER, device_id INTEGER,
  event_type TEXT, event_time TIMESTAMP, lat REAL, lon REAL, speed_kmh REAL, duration_sec INTEGER);
CREATE TABLE dbo.custom_voices (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, vendor_voice_id INTEGER, name TEXT,
  file_size_mb REAL, vendor_path TEXT, ftp_base_url TEXT, vendor_user_id INTEGER, import_type INTEGER,
  vendor_created_at TIMESTAMP, source TEXT, synced_at TIMESTAMP, deleted_at TIMESTAMP);
CREATE TABLE dbo.alarm_rules (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, name TEXT, handling_mode TEXT,
  process_mode TEXT, auto_outcome TEXT, popup_enabled INTEGER, notify_enabled INTEGER, sound_enabled INTEGER, group_id INTEGER,
  priority INTEGER, enabled INTEGER, created_at TIMESTAMP, updated_at TIMESTAMP);
CREATE TABLE dbo.alarm_rule_types (rule_id INTEGER, alarm_type_id INTEGER);
CREATE TABLE dbo.trips (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, device_id INTEGER, driver_id INTEGER,
  start_time TIMESTAMP, end_time TIMESTAMP, start_lat REAL, start_lon REAL, end_lat REAL, end_lon REAL, distance_km NUMERIC,
  driving_seconds INTEGER, idle_seconds INTEGER, max_speed_kmh REAL, avg_speed_kmh REAL, stop_count INTEGER DEFAULT 0,
  alarm_count INTEGER DEFAULT 0, created_at TIMESTAMP, dispatch_id INTEGER);
CREATE TABLE dbo.trip_stops (id INTEGER PRIMARY KEY AUTOINCREMENT, trip_id INTEGER, tenant_id INTEGER, stop_type TEXT,
  start_time TIMESTAMP, end_time TIMESTAMP, lat REAL, lon REAL, address TEXT);
CREATE TABLE dbo.protocols (code TEXT PRIMARY KEY, name TEXT);
CREATE TABLE dbo.device_models (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT);
CREATE TABLE dbo.device_model_protocols (model_id INTEGER, protocol_code TEXT);
CREATE TABLE dbo.object_types (id INTEGER PRIMARY KEY, name TEXT, category INTEGER);
CREATE TABLE dbo.menu_items (id INTEGER PRIMARY KEY AUTOINCREMENT, parent_id INTEGER, menu_key TEXT, title TEXT,
  route_key TEXT, route_path TEXT, icon TEXT, required_permission_code TEXT, sort_order INTEGER DEFAULT 0,
  is_visible INTEGER DEFAULT 1, is_active INTEGER DEFAULT 1);
CREATE TABLE dbo.menu_operations (id INTEGER PRIMARY KEY AUTOINCREMENT, menu_id INTEGER, operation TEXT,
  permission_code TEXT, label TEXT, sort_order INTEGER DEFAULT 0);
CREATE TABLE dbo.audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, actor_user_id INTEGER, action TEXT,
  entity_type TEXT, entity_id TEXT, before_data TEXT, after_data TEXT, ip_address TEXT, user_agent TEXT, request_id TEXT,
  occurred_at TIMESTAMP);
CREATE TABLE dbo.devices (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, group_id INTEGER,
  vendor_vehicle_id INTEGER, name TEXT, terminal_no TEXT, model_id INTEGER, protocol_code INTEGER, object_type_id INTEGER,
  plate_color TEXT, sim_number TEXT, camera_count INTEGER, camera_lines TEXT, frame_no TEXT, remark TEXT,
  activated_at TIMESTAMP, expires_at TIMESTAMP, insurance_due_at TIMESTAMP, maintenance_due_at TIMESTAMP,
  vendor_created_at TIMESTAMP, synced_at TIMESTAMP, created_at TIMESTAMP, updated_at TIMESTAMP, deleted_at TIMESTAMP,
  driving_license TEXT, driver_name TEXT, driver_card TEXT, driver_phone TEXT, driver_gender INTEGER, driver_remark TEXT,
  vendor_updated_at TIMESTAMP, iccid TEXT, terminal_model TEXT, hardware_version TEXT, firmware_version TEXT,
  terminal_properties TEXT, properties_synced_at TIMESTAMP, vehicle_id INTEGER);
CREATE TABLE dbo.device_groups (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, owner_user_id INTEGER,
  vendor_group_id INTEGER, name TEXT, email TEXT, phone TEXT, synced_at TIMESTAMP, created_at TIMESTAMP,
  updated_at TIMESTAMP, deleted_at TIMESTAMP);
CREATE TABLE dbo.vendor_users (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, vendor_user_id INTEGER,
  parent_vendor_user_id INTEGER, user_name TEXT, name TEXT, email TEXT, phone TEXT, white_ip TEXT, remark TEXT,
  weight INTEGER, is_key_owner INTEGER DEFAULT 0, synced_at TIMESTAMP, created_at TIMESTAMP, deleted_at TIMESTAMP);
CREATE TABLE dbo.device_renewals (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, requested_by INTEGER,
  years INTEGER, terminal_nos TEXT, coins_consumed REAL, success_count INTEGER, created_at TIMESTAMP);
CREATE TABLE dbo.maintenance_reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, device_id INTEGER,
  reminder_type TEXT, due_date DATE, due_mileage_km REAL, status TEXT DEFAULT 'OPEN', notified_at TIMESTAMP,
  completed_at TIMESTAMP, created_at TIMESTAMP);
CREATE TABLE dbo.commands (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, requested_by INTEGER, command_type TEXT,
  vendor_endpoint TEXT, payload TEXT, target_count INTEGER, status TEXT, created_at TIMESTAMP, completed_at TIMESTAMP);
CREATE TABLE dbo.command_targets (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, command_id INTEGER, device_id INTEGER,
  terminal_no TEXT, vendor_command_no TEXT, status TEXT, fail_reason TEXT, result TEXT, vendor_cmd_type INTEGER,
  vendor_result TEXT, poll_attempts INTEGER DEFAULT 0, sent_at TIMESTAMP, finished_at TIMESTAMP);
CREATE TABLE dbo.device_passthrough_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, device_id INTEGER,
  vendor_message_id TEXT, message_type INTEGER, content TEXT, vendor_created_at TIMESTAMP, vendor_updated_at TIMESTAMP,
  synced_at TIMESTAMP);
CREATE TABLE dbo.device_video_files (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, device_id INTEGER, channel INTEGER,
  begin_time TIMESTAMP, end_time TIMESTAMP, data_type INTEGER, stream_type INTEGER, file_size_mb REAL, synced_at TIMESTAMP);
CREATE TABLE dbo.video_export_jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, device_id INTEGER, requested_by INTEGER,
  channel INTEGER, start_time TIMESTAMP, end_time TIMESTAMP, data_type INTEGER, stream_type INTEGER, vendor_uuid TEXT,
  status TEXT, vendor_status INTEGER, vendor_url TEXT, error TEXT, created_at TIMESTAMP, ready_at TIMESTAMP, checked_at TIMESTAMP);
CREATE TABLE dbo.vehicles (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, vehicle_number TEXT, vehicle_type TEXT,
  make TEXT, model TEXT, year_of_manufacture INTEGER, chassis_number TEXT, engine_number TEXT, color TEXT,
  status TEXT DEFAULT 'ACTIVE', remarks TEXT, passenger_capacity INTEGER, created_at TIMESTAMP, updated_at TIMESTAMP,
  deleted_at TIMESTAMP);
CREATE TABLE dbo.device_latest_state (device_id INTEGER PRIMARY KEY, tenant_id INTEGER, device_time TIMESTAMP, received_at TIMESTAMP,
  lat REAL, lon REAL, speed_kmh REAL, direction_deg INTEGER, altitude_m REAL, mileage_km REAL, status_code INTEGER,
  acc_on INTEGER, position_mode INTEGER, battery_pct INTEGER, gsm_signal INTEGER, network_type INTEGER, sensors TEXT,
  active_alarm TEXT, video_capable INTEGER, updated_at TIMESTAMP);
CREATE TABLE dbo.device_positions (tenant_id INTEGER, device_id INTEGER, device_time TIMESTAMP, received_at TIMESTAMP, lat REAL,
  lon REAL, speed_kmh REAL, direction_deg INTEGER, altitude_m REAL, mileage_km REAL, acc_on INTEGER, run_state INTEGER,
  position_state INTEGER, battery_pct INTEGER, is_backfill INTEGER, extra TEXT);
CREATE TABLE dbo.vendor_accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id INTEGER, base_url TEXT,
  api_version TEXT, secret_ref TEXT, status TEXT);
"""


@pytest.fixture()
def engine(tmp_path):
    eng = db.make_engine("sqlite://", str(tmp_path / "dbo.sqlite"))
    with eng.begin() as c:
        for stmt in DDL.split(";"):
            if stmt.strip():
                c.execute(text(stmt))
    db.set_engine(eng)
    resolver.invalidate_catalog(); resolver.invalidate_all_roles()
    resolver._users.clear(); resolver._tenants.clear()
    yield eng
    db.set_engine(None)


@pytest.fixture()
def seeded(engine):
    from app.security import passwords
    with engine.begin() as c:
        c.execute(text("INSERT INTO dbo.tenants (code, name, status, s3_prefix) VALUES ('ACME','Acme','ACTIVE','acme')"))
        c.execute(text("INSERT INTO dbo.roles (code, description) VALUES ('ADMIN','Admin'), ('VIEWER','Viewer')"))
        c.execute(text("INSERT INTO dbo.permissions VALUES ('device.read','r','TENANT'), ('device.write','w','TENANT'), "
                       "('tenant.manage','m','PLATFORM'), ('driver.app','d','TENANT')"))
        c.execute(text("INSERT INTO dbo.users (tenant_id, email, display_name, password_hash, role_id) "
                       "VALUES (1, 'admin@acme.test', 'Admin', :h, 1)"), {"h": passwords.hash_password("Passw0rd!!x")})
        c.execute(text("INSERT INTO dbo.menu_items (menu_key, title, route_path, required_permission_code, sort_order) "
                       "VALUES ('devices','Devices','/devices','device.read',1), ('admin','Admin','/admin','tenant.manage',2)"))
        c.execute(text("INSERT INTO dbo.menu_operations (menu_id, operation, permission_code, label) VALUES "
                       "(1,'READ','device.read','Devices'), (1,'UPDATE','device.write','Devices')"))
    return engine


@pytest.fixture()
def with_devices(seeded):
    with seeded.begin() as c:
        c.execute(text("INSERT INTO dbo.devices (tenant_id, vendor_vehicle_id, name, terminal_no) VALUES "
                       "(1, 43, 'bus-1', '863000000001'), (1, NULL, 'unlinked', NULL)"))
        c.execute(text("INSERT INTO dbo.permissions VALUES ('track.read','t','TENANT')"))
    return seeded
