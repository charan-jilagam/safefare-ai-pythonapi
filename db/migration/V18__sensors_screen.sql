/*
  Seed data only (no DDL). Idempotent.
  - New "Sensors" screen (menu_key sensors, route /sensors) for bus sensor readings, stop visits and passenger counts
    (SensorController / BmsController). Visible with sensor.read.
  - Screen operations: READ  sensor.read   (sensor types, readings, stop visits, BMS comparison, passenger summary)
                       ACTION sensor.ingest (POST readings, POST stops/recalculate)
  - Grants every operation of the screen to role_id 1 and role_id 2 in every tenant where the role is used.
    role_id 1 (ADMIN) already holds every TENANT code by policy (PermissionResolver); its rows are explicit only.
*/
INSERT INTO dbo.menu_items (menu_key, title, route_key, route_path, icon, required_permission_code, sort_order,
                            is_visible, is_active)
SELECT 'sensors', 'Sensors', 'sensors', '/sensors', 'cpu', 'sensor.read', 47, 1, 1
WHERE NOT EXISTS (SELECT 1 FROM dbo.menu_items WHERE menu_key = 'sensors');
GO

INSERT INTO dbo.menu_operations (menu_id, operation, permission_code, label, sort_order)
SELECT m.id, v.operation, v.code, v.label, v.sort_order
FROM (VALUES ('sensors', 'READ',   'sensor.read',   'Sensors', 10),
             ('sensors', 'ACTION', 'sensor.ingest', 'Sensors', 11))
         AS v (menu_key, operation, code, label, sort_order)
JOIN dbo.menu_items m ON m.menu_key = v.menu_key
WHERE NOT EXISTS (SELECT 1 FROM dbo.menu_operations o WHERE o.menu_id = m.id AND o.permission_code = v.code);
GO

INSERT INTO dbo.role_permissions (tenant_id, role_id, permission_code)
SELECT DISTINCT t.tenant_id, t.role_id, o.permission_code
FROM (SELECT tenant_id, role_id FROM dbo.users
      WHERE role_id IN (1, 2) AND tenant_id IS NOT NULL AND deleted_at IS NULL
      UNION
      SELECT tenant_id, role_id FROM dbo.role_permissions WHERE role_id IN (1, 2)) AS t
JOIN dbo.roles r ON r.role_id = t.role_id
CROSS JOIN (SELECT o.permission_code
            FROM dbo.menu_operations o
            JOIN dbo.menu_items m ON m.id = o.menu_id
            WHERE m.menu_key = 'sensors') AS o
WHERE NOT EXISTS (SELECT 1 FROM dbo.role_permissions x
                  WHERE x.tenant_id = t.tenant_id AND x.role_id = t.role_id AND x.permission_code = o.permission_code);
GO
