/*
  Seed data only (no DDL). Idempotent.
  - trip.manage: create, edit and delete recorded trips (POST / PUT / DELETE /api/v1/trips).
*/
INSERT INTO dbo.permissions (code, description)
SELECT v.code, v.description
FROM (VALUES ('trip.manage', 'Create, edit and delete recorded trips')) AS v(code, description)
WHERE NOT EXISTS (SELECT 1 FROM dbo.permissions p WHERE p.code = v.code);

INSERT INTO dbo.role_permissions (role_id, permission_code)
SELECT r.role_id, m.permission_code
FROM (VALUES ('PLATFORM_ADMIN', 'trip.manage'), ('ADMIN', 'trip.manage'), ('MANAGER', 'trip.manage'))
         AS m(role_code, permission_code)
JOIN dbo.roles r ON r.code = m.role_code
WHERE NOT EXISTS (SELECT 1 FROM dbo.role_permissions rp
                  WHERE rp.role_id = r.role_id AND rp.permission_code = m.permission_code);
