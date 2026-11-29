/*
  V10: Safe-Fare Admin (platform user), tenant-specific role permissions, granular CRUD permissions.

  Flyway runs this file in one transaction on SQL Server: if any statement fails, nothing is changed.
  Take a database backup before running it; the backup is the rollback (see docs/rbac-tenant-access-proposal.md).

  1. users.tenant_id becomes NULL-able. A user with tenant_id NULL is the central Safe-Fare Admin (platform scope).
     - Actor columns (created_by, requested_by, handled_by, ...) reference users(id) only, so the Safe-Fare Admin can
       be recorded when acting inside a tenant.
     - Membership columns (drivers.user_id, device_groups.owner_user_id, notifications.user_id, push_tokens.user_id)
       keep the composite (tenant_id, user_id) key: those users must belong to that tenant.
     - Sessions and preferences reference users(id); their tenant_id is NULL for the platform user.
  2. permissions.scope: TENANT codes can be assigned to roles per tenant; PLATFORM codes never can.
  3. Granular permission codes replace the CRUD-style legacy codes (user.manage, device.manage, driver.manage,
     geofence.manage, group.write, alarm.rule.manage, trip.manage). Business-action codes are kept.
  4. role_permissions becomes tenant-specific: PK (tenant_id, role_id, permission_code).
     Existing (global) assignments are copied ONLY to tenants that actually have active users with that role,
     mapped to the granular codes. ADMIN rows are not stored: ADMIN has every TENANT code by protected policy.
  5. PLATFORM_ADMIN and SUPER_ADMIN are merged into ADMIN (one administrator role). Switch-created shadow accounts
     (SUPER_ADMIN, no password) are soft-deleted.
  6. DISPATCHER and VIEWER global roles (no default assignments: each tenant configures them).
  7. menu_operations: global screen -> operation -> permission mapping. New admin screens.
  8. The Safe-Fare Admin user (tenant_id NULL, role ADMIN, no password: set it once with the platform bootstrap).
*/

-- ==================================================================================================
-- 1. users.tenant_id NULL-able
-- ==================================================================================================
ALTER TABLE dbo.users                  DROP CONSTRAINT fk_users_parent;
ALTER TABLE dbo.user_refresh_tokens    DROP CONSTRAINT fk_refresh_user;
ALTER TABLE dbo.user_preferences       DROP CONSTRAINT fk_prefs_user;
ALTER TABLE dbo.device_groups          DROP CONSTRAINT fk_groups_owner;
ALTER TABLE dbo.drivers                DROP CONSTRAINT fk_drivers_user;
ALTER TABLE dbo.alarms                 DROP CONSTRAINT fk_alarms_handler;
ALTER TABLE dbo.alarm_actions          DROP CONSTRAINT fk_alarm_actions_actor;
ALTER TABLE dbo.alarm_actions          DROP CONSTRAINT fk_alarm_actions_assignee;
ALTER TABLE dbo.commands               DROP CONSTRAINT fk_commands_user;
ALTER TABLE dbo.video_export_jobs      DROP CONSTRAINT fk_video_jobs_user;
ALTER TABLE dbo.geofences              DROP CONSTRAINT fk_geofences_user;
ALTER TABLE dbo.push_tokens            DROP CONSTRAINT fk_push_user;
ALTER TABLE dbo.notifications          DROP CONSTRAINT fk_notifications_user;
ALTER TABLE dbo.report_schedules       DROP CONSTRAINT fk_report_schedules_user;
ALTER TABLE dbo.report_jobs            DROP CONSTRAINT fk_report_jobs_user;
ALTER TABLE dbo.device_renewals        DROP CONSTRAINT fk_device_renewals_user;
ALTER TABLE dbo.dispatches             DROP CONSTRAINT fk_dispatches_creator;
ALTER TABLE dbo.dispatch_swap_requests DROP CONSTRAINT fk_dsr_requested_by;
ALTER TABLE dbo.dispatch_swap_requests DROP CONSTRAINT fk_dsr_decided_by;
ALTER TABLE dbo.driver_leave_requests  DROP CONSTRAINT fk_dlr_requested_by;
ALTER TABLE dbo.driver_leave_requests  DROP CONSTRAINT fk_dlr_decided_by;

ALTER TABLE dbo.users DROP CONSTRAINT uq_users_tenant_id;
ALTER TABLE dbo.users DROP CONSTRAINT fk_users_tenant_id;
DROP INDEX uq_users_tenant_email ON dbo.users;
DROP INDEX uq_users_tenant_phone ON dbo.users;
DROP INDEX uq_users_tenant_vendor_user ON dbo.users;
DROP INDEX ix_users_parent ON dbo.users;
GO

ALTER TABLE dbo.users ALTER COLUMN tenant_id bigint NULL;
GO

ALTER TABLE dbo.users ADD CONSTRAINT fk_users_tenant_id FOREIGN KEY (tenant_id) REFERENCES dbo.tenants (id);
ALTER TABLE dbo.users ADD CONSTRAINT uq_users_tenant_id UNIQUE (tenant_id, id);
-- NULL tenant_id values compare equal in these indexes, so platform users also get unique e-mails and phones.
CREATE UNIQUE INDEX uq_users_tenant_email ON dbo.users (tenant_id, email)
    WHERE deleted_at IS NULL AND email IS NOT NULL;
CREATE UNIQUE INDEX uq_users_tenant_phone ON dbo.users (tenant_id, phone)
    WHERE deleted_at IS NULL AND phone IS NOT NULL;
CREATE UNIQUE INDEX uq_users_tenant_vendor_user ON dbo.users (tenant_id, vendor_user_id)
    WHERE vendor_user_id IS NOT NULL;
CREATE INDEX ix_users_parent ON dbo.users (tenant_id, parent_user_id);
GO

ALTER TABLE dbo.users ADD CONSTRAINT fk_users_parent
    FOREIGN KEY (tenant_id, parent_user_id) REFERENCES dbo.users (tenant_id, id);

-- Membership: the referenced user must belong to the same tenant.
ALTER TABLE dbo.device_groups ADD CONSTRAINT fk_groups_owner
    FOREIGN KEY (tenant_id, owner_user_id) REFERENCES dbo.users (tenant_id, id);
ALTER TABLE dbo.drivers ADD CONSTRAINT fk_drivers_user
    FOREIGN KEY (tenant_id, user_id) REFERENCES dbo.users (tenant_id, id);
ALTER TABLE dbo.push_tokens ADD CONSTRAINT fk_push_user
    FOREIGN KEY (tenant_id, user_id) REFERENCES dbo.users (tenant_id, id) ON DELETE CASCADE;
ALTER TABLE dbo.notifications ADD CONSTRAINT fk_notifications_user
    FOREIGN KEY (tenant_id, user_id) REFERENCES dbo.users (tenant_id, id) ON DELETE CASCADE;

-- Actors: a user of that tenant or the Safe-Fare Admin (checked by the application).
ALTER TABLE dbo.alarms ADD CONSTRAINT fk_alarms_handler FOREIGN KEY (handled_by) REFERENCES dbo.users (id);
ALTER TABLE dbo.alarm_actions ADD CONSTRAINT fk_alarm_actions_actor FOREIGN KEY (actor_user_id) REFERENCES dbo.users (id);
ALTER TABLE dbo.alarm_actions ADD CONSTRAINT fk_alarm_actions_assignee FOREIGN KEY (assignee_user_id) REFERENCES dbo.users (id);
ALTER TABLE dbo.commands ADD CONSTRAINT fk_commands_user FOREIGN KEY (requested_by) REFERENCES dbo.users (id);
ALTER TABLE dbo.video_export_jobs ADD CONSTRAINT fk_video_jobs_user FOREIGN KEY (requested_by) REFERENCES dbo.users (id);
ALTER TABLE dbo.geofences ADD CONSTRAINT fk_geofences_user FOREIGN KEY (created_by) REFERENCES dbo.users (id);
ALTER TABLE dbo.report_schedules ADD CONSTRAINT fk_report_schedules_user FOREIGN KEY (created_by) REFERENCES dbo.users (id);
ALTER TABLE dbo.report_jobs ADD CONSTRAINT fk_report_jobs_user FOREIGN KEY (requested_by) REFERENCES dbo.users (id);
ALTER TABLE dbo.device_renewals ADD CONSTRAINT fk_device_renewals_user FOREIGN KEY (requested_by) REFERENCES dbo.users (id);
ALTER TABLE dbo.dispatches ADD CONSTRAINT fk_dispatches_creator FOREIGN KEY (created_by) REFERENCES dbo.users (id);
ALTER TABLE dbo.dispatch_swap_requests ADD CONSTRAINT fk_dsr_requested_by FOREIGN KEY (requested_by) REFERENCES dbo.users (id);
ALTER TABLE dbo.dispatch_swap_requests ADD CONSTRAINT fk_dsr_decided_by FOREIGN KEY (decided_by) REFERENCES dbo.users (id);
ALTER TABLE dbo.driver_leave_requests ADD CONSTRAINT fk_dlr_requested_by FOREIGN KEY (requested_by) REFERENCES dbo.users (id);
ALTER TABLE dbo.driver_leave_requests ADD CONSTRAINT fk_dlr_decided_by FOREIGN KEY (decided_by) REFERENCES dbo.users (id);

-- Sessions and preferences: keyed by user; tenant_id is NULL for the platform user.
ALTER TABLE dbo.user_refresh_tokens ALTER COLUMN tenant_id bigint NULL;
ALTER TABLE dbo.user_refresh_tokens ADD CONSTRAINT fk_refresh_user
    FOREIGN KEY (user_id) REFERENCES dbo.users (id) ON DELETE CASCADE;

ALTER TABLE dbo.user_preferences DROP CONSTRAINT pk_user_preferences;
GO
ALTER TABLE dbo.user_preferences ALTER COLUMN tenant_id bigint NULL;
ALTER TABLE dbo.user_preferences ADD CONSTRAINT pk_user_preferences PRIMARY KEY (user_id);
ALTER TABLE dbo.user_preferences ADD CONSTRAINT fk_prefs_user
    FOREIGN KEY (user_id) REFERENCES dbo.users (id) ON DELETE CASCADE;
GO

-- ==================================================================================================
-- 2. Permission scope
-- ==================================================================================================
ALTER TABLE dbo.permissions ADD scope varchar(10) NOT NULL
    CONSTRAINT df_permissions_scope DEFAULT 'TENANT'
    CONSTRAINT ck_permissions_scope CHECK (scope IN ('TENANT', 'PLATFORM'));
GO

UPDATE dbo.permissions SET scope = 'PLATFORM' WHERE code IN ('tenant.all', 'role.manage', 'menu.manage', 'reference.manage');
UPDATE dbo.permissions SET description = 'Platform: list tenants and select a tenant to work in' WHERE code = 'tenant.all';
UPDATE dbo.permissions SET description = 'Platform: create, edit and delete global role definitions' WHERE code = 'role.manage';
UPDATE dbo.permissions SET description = 'Platform: manage global menus and screen operations' WHERE code = 'menu.manage';
UPDATE dbo.permissions SET description = 'Platform: manage shared reference data' WHERE code = 'reference.manage';

-- ==================================================================================================
-- 3. Granular permission codes
-- ==================================================================================================
INSERT INTO dbo.permissions (code, description, scope)
SELECT v.code, v.description, v.scope
FROM (VALUES
        ('permission.manage',      'Platform: manage the global permission catalog', 'PLATFORM'),
        ('user.read',              'View users',                                     'TENANT'),
        ('user.create',            'Create users',                                   'TENANT'),
        ('user.update',            'Edit users, change status, reset passwords, unlock', 'TENANT'),
        ('user.delete',            'Delete users',                                   'TENANT'),
        ('vendor.user.read',       'View vendor sub-accounts',                       'TENANT'),
        ('vendor.user.create',     'Create vendor sub-accounts',                     'TENANT'),
        ('vendor.user.update',     'Edit vendor sub-accounts',                       'TENANT'),
        ('vendor.user.delete',     'Delete vendor sub-accounts',                     'TENANT'),
        ('audit.read',             'View the audit log',                             'TENANT'),
        ('role.read',              'View global role definitions',                   'TENANT'),
        ('role.permission.read',   'View role permissions of the tenant',            'TENANT'),
        ('role.permission.create', 'Add permissions to roles of the tenant',         'TENANT'),
        ('role.permission.update', 'Replace the permissions of roles of the tenant', 'TENANT'),
        ('role.permission.delete', 'Remove permissions from roles of the tenant',    'TENANT'),
        ('device.create',          'Create vehicles / devices',                      'TENANT'),
        ('device.update',          'Edit vehicles / devices and transfer them between groups', 'TENANT'),
        ('device.delete',          'Delete vehicles / devices',                      'TENANT'),
        ('group.read',             'View device groups',                             'TENANT'),
        ('group.create',           'Create device groups',                           'TENANT'),
        ('group.update',           'Edit device groups',                             'TENANT'),
        ('group.delete',           'Delete device groups',                           'TENANT'),
        ('maintenance.read',       'View maintenance reminders',                     'TENANT'),
        ('maintenance.create',     'Create maintenance reminders',                   'TENANT'),
        ('maintenance.update',     'Edit, complete and cancel maintenance reminders', 'TENANT'),
        ('driver.read',            'View drivers and their assignments',             'TENANT'),
        ('driver.create',          'Create drivers',                                 'TENANT'),
        ('driver.update',          'Edit drivers and assign / end device assignments', 'TENANT'),
        ('driver.delete',          'Delete drivers',                                 'TENANT'),
        ('dispatch.read',          'View dispatches, conflicts and swap requests',   'TENANT'),
        ('dispatch.create',        'Create dispatches',                              'TENANT'),
        ('dispatch.update',        'Edit and cancel dispatches, request / approve / reject swaps', 'TENANT'),
        ('workforce.read',         'View leave requests, shifts, availability and checklists', 'TENANT'),
        ('workforce.create',       'Create leave requests on behalf of drivers',     'TENANT'),
        ('workforce.update',       'Approve and reject leave requests',              'TENANT'),
        ('geofence.read',          'View geofences and geofence events',             'TENANT'),
        ('geofence.create',        'Create geofences',                               'TENANT'),
        ('geofence.update',        'Edit geofences',                                 'TENANT'),
        ('geofence.delete',        'Delete geofences',                               'TENANT'),
        ('voice.read',             'View custom voice reminders',                    'TENANT'),
        ('voice.create',           'Upload custom voice reminders',                  'TENANT'),
        ('alarm.rule.read',        'View alarm rules',                               'TENANT'),
        ('alarm.rule.create',      'Create alarm rules',                             'TENANT'),
        ('alarm.rule.update',      'Edit alarm rules',                               'TENANT'),
        ('alarm.rule.delete',      'Delete alarm rules',                             'TENANT'),
        ('trip.create',            'Create recorded trips',                          'TENANT'),
        ('trip.update',            'Edit recorded trips',                            'TENANT'),
        ('trip.delete',            'Delete recorded trips',                          'TENANT')
     ) AS v(code, description, scope)
WHERE NOT EXISTS (SELECT 1 FROM dbo.permissions p WHERE p.code = v.code);
GO

-- ==================================================================================================
-- 4. Tenant-specific role permissions
-- ==================================================================================================
ALTER TABLE dbo.role_permissions ADD tenant_id bigint NULL;
-- The old key (role_id, permission_code) cannot hold the same assignment for several tenants.
ALTER TABLE dbo.role_permissions DROP CONSTRAINT pk_role_permissions;
GO

-- Legacy (global) assignment -> granular tenant assignment. Each mapping preserves exactly what the legacy code
-- authorised before (e.g. device.read also allowed reading drivers, dispatches, groups, geofences and maintenance).
-- Copied only to tenants with at least one active user holding the role. ADMIN is skipped (protected policy).
INSERT INTO dbo.role_permissions (tenant_id, role_id, permission_code)
SELECT DISTINCT tr.tenant_id, rp.role_id, m.new_code
FROM dbo.role_permissions rp
JOIN dbo.roles r ON r.role_id = rp.role_id AND r.code NOT IN ('ADMIN', 'PLATFORM_ADMIN', 'SUPER_ADMIN')
JOIN (SELECT DISTINCT u.tenant_id, u.role_id
      FROM dbo.users u
      WHERE u.tenant_id IS NOT NULL AND u.deleted_at IS NULL) tr ON tr.role_id = rp.role_id
JOIN (VALUES
        ('user.manage', 'user.read'), ('user.manage', 'user.create'), ('user.manage', 'user.update'),
        ('user.manage', 'user.delete'), ('user.manage', 'audit.read'), ('user.manage', 'role.read'),
        ('user.manage', 'vendor.user.read'), ('user.manage', 'vendor.user.create'),
        ('user.manage', 'vendor.user.update'), ('user.manage', 'vendor.user.delete'),
        ('device.read', 'device.read'), ('device.read', 'group.read'), ('device.read', 'maintenance.read'),
        ('device.read', 'driver.read'), ('device.read', 'dispatch.read'), ('device.read', 'geofence.read'),
        ('device.manage', 'device.create'), ('device.manage', 'device.update'), ('device.manage', 'device.delete'),
        ('device.manage', 'maintenance.create'), ('device.manage', 'maintenance.update'),
        ('group.write', 'group.create'), ('group.write', 'group.update'), ('group.write', 'group.delete'),
        ('driver.manage', 'driver.read'), ('driver.manage', 'driver.create'), ('driver.manage', 'driver.update'),
        ('driver.manage', 'driver.delete'), ('driver.manage', 'dispatch.read'), ('driver.manage', 'dispatch.create'),
        ('driver.manage', 'dispatch.update'), ('driver.manage', 'workforce.read'),
        ('driver.manage', 'workforce.create'), ('driver.manage', 'workforce.update'),
        ('geofence.manage', 'geofence.read'), ('geofence.manage', 'geofence.create'),
        ('geofence.manage', 'geofence.update'), ('geofence.manage', 'geofence.delete'),
        ('geofence.manage', 'voice.read'), ('geofence.manage', 'voice.create'),
        ('command.send', 'command.send'), ('command.send', 'voice.read'), ('command.send', 'voice.create'),
        ('alarm.read', 'alarm.read'), ('alarm.read', 'alarm.rule.read'),
        ('alarm.rule.manage', 'alarm.rule.create'), ('alarm.rule.manage', 'alarm.rule.update'),
        ('alarm.rule.manage', 'alarm.rule.delete'),
        ('trip.manage', 'trip.create'), ('trip.manage', 'trip.update'), ('trip.manage', 'trip.delete'),
        ('alarm.handle', 'alarm.handle'), ('command.critical', 'command.critical'), ('track.read', 'track.read'),
        ('video.live', 'video.live'), ('video.playback', 'video.playback'), ('report.read', 'report.read'),
        ('report.schedule', 'report.schedule'), ('renewal.manage', 'renewal.manage'),
        ('own.data.read', 'own.data.read'), ('driver.app', 'driver.app')
     ) AS m(old_code, new_code) ON m.old_code = rp.permission_code
JOIN dbo.permissions p ON p.code = m.new_code AND p.scope = 'TENANT'
WHERE rp.tenant_id IS NULL;

-- The global rows are now represented per tenant.
DELETE FROM dbo.role_permissions WHERE tenant_id IS NULL;
GO

ALTER TABLE dbo.role_permissions ALTER COLUMN tenant_id bigint NOT NULL;
GO
ALTER TABLE dbo.role_permissions ADD CONSTRAINT pk_role_permissions PRIMARY KEY (tenant_id, role_id, permission_code);
ALTER TABLE dbo.role_permissions ADD CONSTRAINT fk_role_permissions_tenant_id
    FOREIGN KEY (tenant_id) REFERENCES dbo.tenants (id) ON DELETE CASCADE;
-- Supports deleting a role / permission (cascades) and "which tenants use this role".
CREATE INDEX ix_role_permissions_role ON dbo.role_permissions (role_id, tenant_id);
CREATE INDEX ix_role_permissions_permission ON dbo.role_permissions (permission_code);
GO

-- ==================================================================================================
-- 5. One administrator role: merge PLATFORM_ADMIN and SUPER_ADMIN into ADMIN
-- ==================================================================================================
-- Switch-created SUPER_ADMIN shadow accounts (no password) are no longer needed.
UPDATE u SET u.deleted_at = SYSUTCDATETIME(), u.status = 'DISABLED'
FROM dbo.users u JOIN dbo.roles r ON r.role_id = u.role_id
WHERE r.code = 'SUPER_ADMIN' AND u.password_hash IS NULL AND u.deleted_at IS NULL;

UPDATE u SET u.role_id = a.role_id
FROM dbo.users u
JOIN dbo.roles r ON r.role_id = u.role_id AND r.code IN ('PLATFORM_ADMIN', 'SUPER_ADMIN')
CROSS JOIN (SELECT role_id FROM dbo.roles WHERE code = 'ADMIN') a;

DELETE FROM dbo.roles WHERE code IN ('PLATFORM_ADMIN', 'SUPER_ADMIN');

UPDATE dbo.roles SET description = 'Administrator: full access within the tenant' WHERE code = 'ADMIN';

-- ==================================================================================================
-- 6. Additional global roles (permissions are configured per tenant)
-- ==================================================================================================
IF NOT EXISTS (SELECT 1 FROM dbo.roles WHERE code = 'DISPATCHER')
    INSERT INTO dbo.roles (code, description) VALUES ('DISPATCHER', 'Dispatcher: plans dispatches and driver work');
IF NOT EXISTS (SELECT 1 FROM dbo.roles WHERE code = 'VIEWER')
    INSERT INTO dbo.roles (code, description) VALUES ('VIEWER', 'Viewer: read-only access');
GO

-- ==================================================================================================
-- 7. Menus and screen operations
-- ==================================================================================================
UPDATE dbo.menu_items SET required_permission_code = 'driver.read'   WHERE required_permission_code = 'driver.manage' AND menu_key = 'drivers';
UPDATE dbo.menu_items SET required_permission_code = 'dispatch.read' WHERE required_permission_code = 'driver.manage';
UPDATE dbo.menu_items SET required_permission_code = 'geofence.read' WHERE required_permission_code = 'geofence.manage';
UPDATE dbo.menu_items SET required_permission_code = 'user.read'     WHERE required_permission_code = 'user.manage';
UPDATE dbo.menu_items SET required_permission_code = 'device.read'   WHERE required_permission_code IN ('device.manage', 'group.write');
UPDATE dbo.menu_items SET required_permission_code = 'track.read'    WHERE required_permission_code = 'trip.manage';
UPDATE dbo.menu_items SET required_permission_code = 'alarm.rule.read' WHERE required_permission_code = 'alarm.rule.manage';

INSERT INTO dbo.menu_items (menu_key, title, route_key, route_path, icon, required_permission_code, sort_order,
                            is_visible, is_active)
SELECT v.menu_key, v.title, v.route_key, v.route_path, v.icon, v.permission, v.sort_order, 1, 1
FROM (VALUES
        ('global_roles',       'Global Roles',       'global_roles',       '/platform/roles',       'shield',        'role.manage',          6),
        ('permission_catalog', 'Permission Catalog', 'permission_catalog', '/platform/permissions', 'key-round',     'permission.manage',    7),
        ('menu_management',    'Menus & Screens',    'menu_management',    '/platform/menus',       'panel-left',    'menu.manage',          8),
        ('reference_data',     'Reference Data',     'reference_data',     '/platform/reference',   'database',      'reference.manage',     9),
        ('reports',            'Reports',            'reports',            '/reports',              'chart-no-axes-combined', 'report.read', 125),
        ('user_management',    'Users',              'user_management',    '/users',                'users',         'user.read',          150),
        ('role_permissions',   'Role Permissions',   'role_permissions',   '/roles/permissions',    'shield-check',  'role.permission.read', 160),
        ('audit_logs',         'Audit Log',          'audit_logs',         '/audit-logs',           'scroll-text',   'audit.read',         170)
     ) AS v(menu_key, title, route_key, route_path, icon, permission, sort_order)
WHERE NOT EXISTS (SELECT 1 FROM dbo.menu_items m WHERE m.menu_key = v.menu_key);

CREATE TABLE dbo.menu_operations (
    id              bigint IDENTITY(1,1) CONSTRAINT pk_menu_operations PRIMARY KEY,
    menu_id         bigint       NOT NULL
                    CONSTRAINT fk_menu_operations_menu REFERENCES dbo.menu_items (id) ON DELETE CASCADE,
    operation       varchar(10)  NOT NULL,
    permission_code varchar(60)  NOT NULL
                    CONSTRAINT fk_menu_operations_permission REFERENCES dbo.permissions (code) ON DELETE CASCADE,
    label           varchar(120) NOT NULL,
    sort_order      int          NOT NULL CONSTRAINT df_menu_operations_sort DEFAULT 0,
    CONSTRAINT ck_menu_operations_operation CHECK (operation IN ('READ', 'CREATE', 'UPDATE', 'DELETE', 'ACTION')),
    CONSTRAINT uq_menu_operations UNIQUE (menu_id, permission_code)
);
CREATE INDEX ix_menu_operations_permission ON dbo.menu_operations (permission_code);
GO

-- label = the resource (or action) the operation applies to; the UI shows one row per label with
-- independent READ / CREATE / UPDATE / DELETE checkboxes.
INSERT INTO dbo.menu_operations (menu_id, operation, permission_code, label, sort_order)
SELECT m.id, v.operation, v.code, v.label, v.sort_order
FROM (VALUES
        ('dashboard',          'READ',   'device.read',            'Fleet overview',        10),
        ('live_monitoring',    'READ',   'device.read',            'Live map',              10),
        ('live_monitoring',    'ACTION', 'command.send',           'Send device commands',  20),
        ('live_monitoring',    'ACTION', 'command.critical',       'Send critical commands', 30),
        ('live_monitoring',    'ACTION', 'video.live',             'Live video',            40),
        ('trips_tracking',     'READ',   'track.read',             'Trips and tracks',      10),
        ('trips_tracking',     'CREATE', 'trip.create',            'Trips and tracks',      20),
        ('trips_tracking',     'UPDATE', 'trip.update',            'Trips and tracks',      30),
        ('trips_tracking',     'DELETE', 'trip.delete',            'Trips and tracks',      40),
        ('vehicles_assets',    'READ',   'device.read',            'Vehicles',              10),
        ('vehicles_assets',    'CREATE', 'device.create',          'Vehicles',              11),
        ('vehicles_assets',    'UPDATE', 'device.update',          'Vehicles',              12),
        ('vehicles_assets',    'DELETE', 'device.delete',          'Vehicles',              13),
        ('vehicles_assets',    'READ',   'group.read',             'Device groups',         20),
        ('vehicles_assets',    'CREATE', 'group.create',           'Device groups',         21),
        ('vehicles_assets',    'UPDATE', 'group.update',           'Device groups',         22),
        ('vehicles_assets',    'DELETE', 'group.delete',           'Device groups',         23),
        ('vehicles_assets',    'READ',   'maintenance.read',       'Maintenance reminders', 30),
        ('vehicles_assets',    'CREATE', 'maintenance.create',     'Maintenance reminders', 31),
        ('vehicles_assets',    'UPDATE', 'maintenance.update',     'Maintenance reminders', 32),
        ('vehicles_assets',    'ACTION', 'renewal.manage',         'Service renewals',      40),
        ('drivers',            'READ',   'driver.read',            'Drivers',               10),
        ('drivers',            'CREATE', 'driver.create',          'Drivers',               11),
        ('drivers',            'UPDATE', 'driver.update',          'Drivers',               12),
        ('drivers',            'DELETE', 'driver.delete',          'Drivers',               13),
        ('alerts_events',      'READ',   'alarm.read',             'Alerts',                10),
        ('alerts_events',      'ACTION', 'alarm.handle',           'Handle alerts',         20),
        ('alerts_events',      'READ',   'alarm.rule.read',        'Alarm rules',           30),
        ('alerts_events',      'CREATE', 'alarm.rule.create',      'Alarm rules',           31),
        ('alerts_events',      'UPDATE', 'alarm.rule.update',      'Alarm rules',           32),
        ('alerts_events',      'DELETE', 'alarm.rule.delete',      'Alarm rules',           33),
        ('safety_analytics',   'READ',   'alarm.read',             'Safety analytics',      10),
        ('geofences',          'READ',   'geofence.read',          'Geofences',             10),
        ('geofences',          'CREATE', 'geofence.create',        'Geofences',             11),
        ('geofences',          'UPDATE', 'geofence.update',        'Geofences',             12),
        ('geofences',          'DELETE', 'geofence.delete',        'Geofences',             13),
        ('geofences',          'READ',   'voice.read',             'Voice reminders',       20),
        ('geofences',          'CREATE', 'voice.create',           'Voice reminders',       21),
        ('historical_video',   'READ',   'video.playback',         'Recordings and exports', 10),
        ('historical_video',   'ACTION', 'video.live',             'Live video',            20),
        ('dispatch_workforce', 'READ',   'dispatch.read',          'Dispatches',            10),
        ('dispatch_workforce', 'CREATE', 'dispatch.create',        'Dispatches',            11),
        ('dispatch_workforce', 'UPDATE', 'dispatch.update',        'Dispatches',            12),
        ('dispatch_workforce', 'READ',   'workforce.read',         'Leave and shifts',      20),
        ('dispatch_workforce', 'CREATE', 'workforce.create',       'Leave and shifts',      21),
        ('dispatch_workforce', 'UPDATE', 'workforce.update',       'Leave and shifts',      22),
        ('fleet_ai_assistant', 'READ',   'device.read',            'Fleet assistant',       10),
        ('notifications',      'READ',   'device.read',            'Notifications',         10),
        ('profile_settings',   'READ',   'device.read',            'Profile and settings',  10),
        ('global_search',      'READ',   'device.read',            'Global search',         10),
        ('reports',            'READ',   'report.read',            'Reports',               10),
        ('reports',            'ACTION', 'report.schedule',        'Scheduled reports',     20),
        ('user_management',    'READ',   'user.read',              'Users',                 10),
        ('user_management',    'CREATE', 'user.create',            'Users',                 11),
        ('user_management',    'UPDATE', 'user.update',            'Users',                 12),
        ('user_management',    'DELETE', 'user.delete',            'Users',                 13),
        ('user_management',    'READ',   'vendor.user.read',       'Vendor sub-accounts',   20),
        ('user_management',    'CREATE', 'vendor.user.create',     'Vendor sub-accounts',   21),
        ('user_management',    'UPDATE', 'vendor.user.update',     'Vendor sub-accounts',   22),
        ('user_management',    'DELETE', 'vendor.user.delete',     'Vendor sub-accounts',   23),
        ('role_permissions',   'READ',   'role.read',              'Roles',                 10),
        ('role_permissions',   'READ',   'role.permission.read',   'Role permissions',      20),
        ('role_permissions',   'CREATE', 'role.permission.create', 'Role permissions',      21),
        ('role_permissions',   'UPDATE', 'role.permission.update', 'Role permissions',      22),
        ('role_permissions',   'DELETE', 'role.permission.delete', 'Role permissions',      23),
        ('audit_logs',         'READ',   'audit.read',             'Audit log',             10),
        ('tenants',            'ACTION', 'tenant.all',             'Select tenant',         10),
        ('global_roles',       'ACTION', 'role.manage',            'Manage global roles',   10),
        ('permission_catalog', 'ACTION', 'permission.manage',      'Manage permission catalog', 10),
        ('menu_management',    'ACTION', 'menu.manage',            'Manage menus and screens', 10),
        ('reference_data',     'ACTION', 'reference.manage',       'Manage reference data', 10),
        ('my_work',            'READ',   'driver.app',             'My work',               10),
        ('my_shifts',          'READ',   'driver.app',             'My shifts',             10),
        ('my_leave',           'READ',   'driver.app',             'My leave',              10),
        ('shift_checklist',    'READ',   'driver.app',             'Shift checklist',       10),
        ('my_safety',          'READ',   'driver.app',             'My safety',             10),
        ('driver_notifications', 'READ', 'driver.app',             'Notifications',         10)
     ) AS v(menu_key, operation, code, label, sort_order)
JOIN dbo.menu_items m ON m.menu_key = v.menu_key
JOIN dbo.permissions p ON p.code = v.code
WHERE NOT EXISTS (SELECT 1 FROM dbo.menu_operations o WHERE o.menu_id = m.id AND o.permission_code = v.code);
GO

-- ==================================================================================================
-- 8. Retire the legacy CRUD-style codes (cascades remove any remaining assignment). A legacy code can no longer
--    be granted, held or checked, so it cannot act as a wildcard.
-- ==================================================================================================
DELETE FROM dbo.permissions
WHERE code IN ('user.manage', 'device.manage', 'driver.manage', 'geofence.manage', 'group.write',
               'alarm.rule.manage', 'trip.manage');

-- ==================================================================================================
-- 9. The Safe-Fare Admin (platform user). No password: set it once with FLEET_BOOTSTRAP_PLATFORM_ADMIN_*.
-- ==================================================================================================
IF NOT EXISTS (SELECT 1 FROM dbo.users WHERE tenant_id IS NULL AND deleted_at IS NULL)
    INSERT INTO dbo.users (tenant_id, display_name, email, role_id, status)
    SELECT NULL, 'Safe-Fare Admin', 'safefare.admin@safefare.local', r.role_id, 'ACTIVE'
    FROM dbo.roles r WHERE r.code = 'ADMIN';
GO

-- ==================================================================================================
-- 10. Post-conditions (any failure rolls the whole migration back)
-- ==================================================================================================
IF EXISTS (SELECT 1 FROM dbo.role_permissions rp JOIN dbo.permissions p ON p.code = rp.permission_code
           WHERE p.scope = 'PLATFORM')
    THROW 50010, 'V10: a platform permission is assigned to a tenant role', 1;
IF EXISTS (SELECT 1 FROM dbo.role_permissions rp JOIN dbo.roles r ON r.role_id = rp.role_id WHERE r.code = 'ADMIN')
    THROW 50011, 'V10: ADMIN must not have stored assignments (protected policy)', 1;
IF EXISTS (SELECT 1 FROM dbo.roles WHERE code IN ('PLATFORM_ADMIN', 'SUPER_ADMIN'))
    THROW 50012, 'V10: PLATFORM_ADMIN / SUPER_ADMIN still exist', 1;
IF (SELECT COUNT(*) FROM dbo.users WHERE tenant_id IS NULL AND deleted_at IS NULL) <> 1
    THROW 50013, 'V10: expected exactly one Safe-Fare Admin', 1;
IF EXISTS (SELECT 1 FROM dbo.permissions WHERE code IN ('user.manage', 'device.manage', 'driver.manage',
           'geofence.manage', 'group.write', 'alarm.rule.manage', 'trip.manage'))
    THROW 50014, 'V10: legacy permission codes remain', 1;
