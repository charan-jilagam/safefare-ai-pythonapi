/*
  Seed data only (no DDL). Idempotent.
  - vehicle.update (PUT /api/v1/vehicles/{id}) and vehicle.delete (DELETE /api/v1/vehicles/{id}).
  - Vehicles screen (menu_key vehicles): UPDATE and DELETE operations.
  - Grants: roles holding device.update / device.delete get vehicle.update / vehicle.delete (as V13 did for read and
    create), and role_id 2 gets both in every tenant where it is used. ADMIN holds every TENANT code by policy.
*/
INSERT INTO dbo.permissions (code, description, scope)
SELECT v.code, v.description, 'TENANT'
FROM (VALUES ('vehicle.update', 'Edit vehicles'),
             ('vehicle.delete', 'Delete vehicles')) AS v (code, description)
WHERE NOT EXISTS (SELECT 1 FROM dbo.permissions p WHERE p.code = v.code);
GO

INSERT INTO dbo.menu_operations (menu_id, operation, permission_code, label, sort_order)
SELECT m.id, v.operation, v.code, v.label, v.sort_order
FROM (VALUES ('vehicles', 'UPDATE', 'vehicle.update', 'Vehicles', 12),
             ('vehicles', 'DELETE', 'vehicle.delete', 'Vehicles', 13))
         AS v (menu_key, operation, code, label, sort_order)
JOIN dbo.menu_items m ON m.menu_key = v.menu_key
WHERE NOT EXISTS (SELECT 1 FROM dbo.menu_operations o WHERE o.menu_id = m.id AND o.permission_code = v.code);
GO

INSERT INTO dbo.role_permissions (tenant_id, role_id, permission_code)
SELECT DISTINCT g.tenant_id, g.role_id, g.code
FROM (SELECT rp.tenant_id, rp.role_id, m.new_code AS code
      FROM dbo.role_permissions rp
      JOIN (VALUES ('device.update', 'vehicle.update'), ('device.delete', 'vehicle.delete')) AS m (old_code, new_code)
        ON m.old_code = rp.permission_code
      UNION
      SELECT t.tenant_id, 2, c.code
      FROM (SELECT tenant_id FROM dbo.users
            WHERE role_id = 2 AND tenant_id IS NOT NULL AND deleted_at IS NULL
            UNION
            SELECT tenant_id FROM dbo.role_permissions WHERE role_id = 2) AS t
      CROSS JOIN (VALUES ('vehicle.update'), ('vehicle.delete')) AS c (code)
      WHERE EXISTS (SELECT 1 FROM dbo.roles r WHERE r.role_id = 2)) AS g
WHERE NOT EXISTS (SELECT 1 FROM dbo.role_permissions x
                  WHERE x.tenant_id = g.tenant_id AND x.role_id = g.role_id AND x.permission_code = g.code);
GO
