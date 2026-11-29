/*
  Seed data only (no DDL). Idempotent.
  SUPER_ADMIN: full access to every tenant.

  Data stays tenant-scoped: every query is filtered by the tenant in the access token. A super admin reaches
  another tenant with POST /api/v1/platform/switch-tenant, which signs them in to their SUPER_ADMIN account in
  that tenant (created on first switch, same e-mail, no password: it can only be reached by switching).
  Actions taken in a tenant are therefore recorded against a user of that tenant, as the foreign keys require.

  - tenant.all: list all tenants and switch between them. Held only by SUPER_ADMIN (enforced in RoleService).
  - SUPER_ADMIN holds every permission except driver.app (driver-app menus need a linked driver profile).
*/

-- 1. Permission and role.
INSERT INTO dbo.permissions (code, description)
SELECT v.code, v.description
FROM (VALUES ('tenant.all', 'Access every tenant: list tenants and switch between them')) AS v(code, description)
WHERE NOT EXISTS (SELECT 1 FROM dbo.permissions p WHERE p.code = v.code);

IF NOT EXISTS (SELECT 1 FROM dbo.roles WHERE code = 'SUPER_ADMIN')
    INSERT INTO dbo.roles (code, description) VALUES ('SUPER_ADMIN', 'Super administrator: full access to all tenants');

-- 2. Every permission except driver.app.
INSERT INTO dbo.role_permissions (role_id, permission_code)
SELECT r.role_id, p.code
FROM dbo.roles r
CROSS JOIN dbo.permissions p
WHERE r.code = 'SUPER_ADMIN'
  AND p.code <> 'driver.app'
  AND NOT EXISTS (SELECT 1 FROM dbo.role_permissions rp WHERE rp.role_id = r.role_id AND rp.permission_code = p.code);

-- 3. Sidebar menu for the tenant switcher.
INSERT INTO dbo.menu_items (menu_key, title, route_key, route_path, icon, required_permission_code, sort_order,
                            is_visible, is_active)
SELECT v.menu_key, v.title, v.route_key, v.route_path, v.icon, v.permission, v.sort_order, 1, 1
FROM (VALUES ('tenants', 'Tenants', 'tenants', '/tenants', 'building-2', 'tenant.all', 5))
         AS v(menu_key, title, route_key, route_path, icon, permission, sort_order)
WHERE NOT EXISTS (SELECT 1 FROM dbo.menu_items m WHERE m.menu_key = v.menu_key);
