/*
  Seed data only (no DDL). Idempotent.
  - Vehicles screen (menu_key vehicles_assets): adds the vehicle registry operations (V13 permissions), so the
    role-permission screen lists them: READ vehicle.read, CREATE vehicle.create.
  - Grants both to role_id 2 in every tenant where that role is used (has users or permissions).
    role_id 1 (ADMIN) needs no rows: it holds every TENANT code by policy (PermissionResolver) and cannot be edited.
*/
INSERT INTO dbo.menu_operations (menu_id, operation, permission_code, label, sort_order)
SELECT m.id, v.operation, v.code, v.label, v.sort_order
FROM (VALUES ('vehicles_assets', 'READ',   'vehicle.read',   'Vehicle registry', 50),
             ('vehicles_assets', 'CREATE', 'vehicle.create', 'Vehicle registry', 51))
         AS v (menu_key, operation, code, label, sort_order)
JOIN dbo.menu_items m ON m.menu_key = v.menu_key
WHERE NOT EXISTS (SELECT 1 FROM dbo.menu_operations o WHERE o.menu_id = m.id AND o.permission_code = v.code);
GO

INSERT INTO dbo.role_permissions (tenant_id, role_id, permission_code)
SELECT t.tenant_id, 2, c.code
FROM (SELECT tenant_id FROM dbo.users
      WHERE role_id = 2 AND tenant_id IS NOT NULL AND deleted_at IS NULL
      UNION
      SELECT tenant_id FROM dbo.role_permissions WHERE role_id = 2) AS t
CROSS JOIN (VALUES ('vehicle.read'), ('vehicle.create')) AS c (code)
WHERE EXISTS (SELECT 1 FROM dbo.roles r WHERE r.role_id = 2)
  AND NOT EXISTS (SELECT 1 FROM dbo.role_permissions x
                  WHERE x.tenant_id = t.tenant_id AND x.role_id = 2 AND x.permission_code = c.code);
GO
