-- Seed data only (no DDL). Idempotent.
-- Granular permissions for the driver app screens. This is the migration that takes effect: V21 changed nothing,
-- because a wildcard path in its header opened a nested T-SQL comment that swallowed the whole file.
-- Line comments only here, for that reason.
--
-- driver.app stays as the overall driver-app access (the module checkbox of every driver menu, and required by every
-- driver API endpoint); each screen operation gets its own code. They are named driver.app.<screen>.<operation> so
-- they cannot be confused with driver.read / create / update / delete, which mean the fleet owner's driver register.
--
-- - Only operations DriverAppController really has. Nothing here has a DELETE: leave is cancelled (status change).
-- - Status changes that are not a plain add or edit are ACTION checkboxes.
-- - The codes are global (permissions and menus are global); the grant is for tenant 1 only. Other tenants keep their
--   current role_permissions and assign the codes through the role-permission screen.
-- - ADMIN and the Safe-Fare Admin hold every code but driver.app by policy, so they can assign these codes, but the
--   driver menus stay hidden for them and the driver API still answers 403.
-- - driver_notifications stays on driver.app: the screen uses the caller-scoped notifications API.
INSERT INTO dbo.permissions (code, description, scope)
SELECT v.code, v.description, 'TENANT'
FROM (VALUES ('driver.app.work.read',      'Driver app: view own assignment and trips'),
             ('driver.app.work.respond',   'Driver app: accept or decline own trips'),
             ('driver.app.work.execute',   'Driver app: start and complete own trips'),
             ('driver.app.swap.create',    'Driver app: request a swap of an own trip'),
             ('driver.app.shift.read',     'Driver app: view own current shift and working hours'),
             ('driver.app.shift.start',    'Driver app: start own shift'),
             ('driver.app.shift.end',      'Driver app: end own shift'),
             ('driver.app.leave.read',     'Driver app: view own leave requests'),
             ('driver.app.leave.create',   'Driver app: create own leave requests'),
             ('driver.app.leave.cancel',   'Driver app: cancel own leave requests'),
             ('driver.app.checklist.read', 'Driver app: view the shift checklist template and own history'),
             ('driver.app.checklist.submit', 'Driver app: submit own shift checklist'),
             ('driver.app.safety.read',    'Driver app: view own safety events and safety score'),
             ('driver.app.profile.read',   'Driver app: view own profile'),
             ('driver.app.profile.update', 'Driver app: edit own contact details'))
         AS v (code, description)
WHERE NOT EXISTS (SELECT 1 FROM dbo.permissions p WHERE p.code = v.code);
GO

-- View of these screens is now its own code. The menus keep required_permission_code = driver.app.
DELETE o
FROM dbo.menu_operations o
JOIN dbo.menu_items m ON m.id = o.menu_id
WHERE o.permission_code = 'driver.app'
  AND m.menu_key IN ('my_work', 'my_shifts', 'my_leave', 'shift_checklist', 'my_safety');
GO

INSERT INTO dbo.menu_operations (menu_id, operation, permission_code, label, sort_order)
SELECT m.id, v.operation, v.code, v.label, v.sort_order
FROM (VALUES ('my_work',         'READ',   'driver.app.work.read',       'My work',                  10),
             ('my_work',         'ACTION', 'driver.app.work.respond',    'Accept or decline trips',  20),
             ('my_work',         'ACTION', 'driver.app.work.execute',    'Start and complete trips', 30),
             ('my_work',         'CREATE', 'driver.app.swap.create',     'Trip swap requests',       40),
             ('my_shifts',       'READ',   'driver.app.shift.read',      'My shifts',                10),
             ('my_shifts',       'CREATE', 'driver.app.shift.start',     'My shifts',                11),
             ('my_shifts',       'UPDATE', 'driver.app.shift.end',       'My shifts',                12),
             ('my_leave',        'READ',   'driver.app.leave.read',      'My leave',                 10),
             ('my_leave',        'CREATE', 'driver.app.leave.create',    'My leave',                 11),
             ('my_leave',        'ACTION', 'driver.app.leave.cancel',    'Cancel leave request',     20),
             ('shift_checklist', 'READ',   'driver.app.checklist.read',  'Shift checklist',          10),
             ('shift_checklist', 'CREATE', 'driver.app.checklist.submit', 'Shift checklist',         11),
             ('my_safety',       'READ',   'driver.app.safety.read',     'My safety',                10),
             ('my_profile',      'READ',   'driver.app.profile.read',    'My profile',               10),
             ('my_profile',      'UPDATE', 'driver.app.profile.update',  'My profile',               11))
         AS v (menu_key, operation, code, label, sort_order)
JOIN dbo.menu_items m ON m.menu_key = v.menu_key
WHERE NOT EXISTS (SELECT 1 FROM dbo.menu_operations o WHERE o.menu_id = m.id AND o.permission_code = v.code);
GO

-- Tenant 1: the roles that already have the driver app keep everything they could do.
INSERT INTO dbo.role_permissions (tenant_id, role_id, permission_code)
SELECT h.tenant_id, h.role_id, p.code
FROM dbo.role_permissions h
JOIN dbo.permissions p ON p.code LIKE 'driver.app.%'
WHERE h.tenant_id = 1 AND h.permission_code = 'driver.app'
  AND NOT EXISTS (SELECT 1 FROM dbo.role_permissions x
                  WHERE x.tenant_id = h.tenant_id AND x.role_id = h.role_id AND x.permission_code = p.code);
GO

-- Post-conditions (a failure rolls the migration back).
IF (SELECT COUNT(*) FROM dbo.permissions WHERE code LIKE 'driver.app.%' AND scope = 'TENANT') <> 15
    THROW 50220, 'V22: expected 15 driver.app.* TENANT permissions', 1;
IF (SELECT COUNT(*) FROM dbo.menu_operations o JOIN dbo.menu_items m ON m.id = o.menu_id
    WHERE o.permission_code LIKE 'driver.app.%') <> 15
    THROW 50221, 'V22: expected 15 driver.app.* menu operations', 1;
IF EXISTS (SELECT 1 FROM dbo.role_permissions rp WHERE rp.permission_code LIKE 'driver.app.%' AND rp.tenant_id <> 1)
    THROW 50222, 'V22: driver.app.* must be granted in tenant 1 only', 1;
GO
