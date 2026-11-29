/*
  Seed data only (no DDL). Idempotent.
  - New "Vehicles" screen (menu_key vehicles) for the vehicle registry (GET/POST /api/v1/vehicles), separate from
    the devices screen (menu_key vehicles_assets, route /vehicles). Visible with vehicle.read.
  - Moves the vehicle.read / vehicle.create operations that V14 put on vehicles_assets to the new screen.
  Role grants are unchanged: role_id 2 holds both codes (V13 / V14); ADMIN holds every TENANT code by policy.
*/
INSERT INTO dbo.menu_items (menu_key, title, route_key, route_path, icon, required_permission_code, sort_order,
                            is_visible, is_active)
SELECT 'vehicles', 'Vehicles', 'vehicles', '/vehicle-registry', 'bus', 'vehicle.read', 45, 1, 1
WHERE NOT EXISTS (SELECT 1 FROM dbo.menu_items WHERE menu_key = 'vehicles');
GO

-- Drop the V14 rows from the devices screen ...
DELETE o
FROM dbo.menu_operations o
JOIN dbo.menu_items m ON m.id = o.menu_id
WHERE m.menu_key = 'vehicles_assets' AND o.permission_code IN ('vehicle.read', 'vehicle.create');
GO

-- ... and add them to the Vehicles screen.
INSERT INTO dbo.menu_operations (menu_id, operation, permission_code, label, sort_order)
SELECT m.id, v.operation, v.code, v.label, v.sort_order
FROM (VALUES ('vehicles', 'READ',   'vehicle.read',   'Vehicles', 10),
             ('vehicles', 'CREATE', 'vehicle.create', 'Vehicles', 11))
         AS v (menu_key, operation, code, label, sort_order)
JOIN dbo.menu_items m ON m.menu_key = v.menu_key
WHERE NOT EXISTS (SELECT 1 FROM dbo.menu_operations o WHERE o.menu_id = m.id AND o.permission_code = v.code);
GO
