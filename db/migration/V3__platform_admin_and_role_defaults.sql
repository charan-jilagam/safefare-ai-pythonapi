/*
  Seed data only (no DDL). Idempotent, so it coexists with the dev-only V2 demo grants.
  - role.manage / reference.manage: shared (cross-tenant) tables, held only by PLATFORM_ADMIN.
  - device.manage: create, edit and delete devices through the vendor-first API.
  - Default role-permission matrix for the seeded roles.
*/
INSERT INTO dbo.permissions (code, description)
SELECT v.code, v.description
FROM (VALUES ('role.manage',      'Manage shared roles and role permissions'),
             ('reference.manage', 'Manage local attributes of shared reference data'),
             ('device.manage',    'Create, edit and delete devices')) AS v(code, description)
WHERE NOT EXISTS (SELECT 1 FROM dbo.permissions p WHERE p.code = v.code);

IF NOT EXISTS (SELECT 1 FROM dbo.roles WHERE code = 'PLATFORM_ADMIN')
    INSERT INTO dbo.roles (code, description) VALUES ('PLATFORM_ADMIN', 'SafeFare platform administration');

INSERT INTO dbo.role_permissions (role_id, permission_code)
SELECT r.role_id, m.permission_code
FROM (VALUES
        ('PLATFORM_ADMIN', 'role.manage'), ('PLATFORM_ADMIN', 'menu.manage'), ('PLATFORM_ADMIN', 'reference.manage'),
        ('PLATFORM_ADMIN', 'user.manage'), ('PLATFORM_ADMIN', 'device.read'), ('PLATFORM_ADMIN', 'track.read'),
        ('PLATFORM_ADMIN', 'alarm.read'), ('PLATFORM_ADMIN', 'report.read'), ('PLATFORM_ADMIN', 'video.live'),
        ('PLATFORM_ADMIN', 'video.playback'), ('PLATFORM_ADMIN', 'alarm.handle'), ('PLATFORM_ADMIN', 'command.send'),
        ('PLATFORM_ADMIN', 'group.write'), ('PLATFORM_ADMIN', 'device.manage'), ('PLATFORM_ADMIN', 'driver.manage'),
        ('PLATFORM_ADMIN', 'geofence.manage'), ('PLATFORM_ADMIN', 'alarm.rule.manage'), ('PLATFORM_ADMIN', 'report.schedule'),
        ('PLATFORM_ADMIN', 'renewal.manage'), ('PLATFORM_ADMIN', 'command.critical'), ('PLATFORM_ADMIN', 'own.data.read'),

        ('ADMIN', 'user.manage'), ('ADMIN', 'device.read'), ('ADMIN', 'track.read'), ('ADMIN', 'alarm.read'),
        ('ADMIN', 'report.read'), ('ADMIN', 'video.live'), ('ADMIN', 'video.playback'), ('ADMIN', 'alarm.handle'),
        ('ADMIN', 'command.send'), ('ADMIN', 'group.write'), ('ADMIN', 'device.manage'), ('ADMIN', 'driver.manage'),
        ('ADMIN', 'geofence.manage'), ('ADMIN', 'alarm.rule.manage'), ('ADMIN', 'report.schedule'),
        ('ADMIN', 'renewal.manage'), ('ADMIN', 'command.critical'), ('ADMIN', 'own.data.read'),

        ('MANAGER', 'device.read'), ('MANAGER', 'track.read'), ('MANAGER', 'alarm.read'), ('MANAGER', 'report.read'),
        ('MANAGER', 'video.live'), ('MANAGER', 'video.playback'), ('MANAGER', 'alarm.handle'), ('MANAGER', 'command.send'),
        ('MANAGER', 'group.write'), ('MANAGER', 'device.manage'), ('MANAGER', 'driver.manage'),
        ('MANAGER', 'geofence.manage'), ('MANAGER', 'alarm.rule.manage'), ('MANAGER', 'report.schedule'),
        ('MANAGER', 'own.data.read'),

        ('OPERATOR', 'device.read'), ('OPERATOR', 'track.read'), ('OPERATOR', 'alarm.read'), ('OPERATOR', 'report.read'),
        ('OPERATOR', 'video.live'), ('OPERATOR', 'video.playback'), ('OPERATOR', 'alarm.handle'),
        ('OPERATOR', 'command.send'), ('OPERATOR', 'own.data.read'),

        ('DRIVER', 'own.data.read')) AS m(role_code, permission_code)
JOIN dbo.roles r ON r.code = m.role_code
WHERE NOT EXISTS (SELECT 1 FROM dbo.role_permissions rp
                  WHERE rp.role_id = r.role_id AND rp.permission_code = m.permission_code);
