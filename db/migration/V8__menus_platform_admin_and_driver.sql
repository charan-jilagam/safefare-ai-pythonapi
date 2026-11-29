/*
  Seed data only (no DDL). Idempotent.
  Sidebar menus for the web app (PLATFORM_ADMIN, the fleet owner) and the driver app (DRIVER).

  GET /api/v1/me/menus returns the active, visible items whose required_permission_code the user holds, so each
  role sees its own set through permissions (menus are not assigned to roles directly):
  - fleet menus need fleet permissions (device.read, alarm.read, ...), which DRIVER does not hold;
  - driver menus need driver.app, which only DRIVER holds. (own.data.read cannot be used for this: PLATFORM_ADMIN,
    ADMIN, MANAGER and OPERATOR hold it too.)
  A menu only controls visibility; every API still enforces its own permission and the tenant / driver data scope.
*/

-- 1. Permission for the driver-app menus, granted to DRIVER only.
INSERT INTO dbo.permissions (code, description)
SELECT v.code, v.description
FROM (VALUES ('driver.app', 'Use the driver mobile app menus')) AS v(code, description)
WHERE NOT EXISTS (SELECT 1 FROM dbo.permissions p WHERE p.code = v.code);

-- 2. Role permissions. PLATFORM_ADMIN: every fleet permission (re-asserted so the menus below are all reachable).
--    DRIVER: own data plus the driver-app menus.
INSERT INTO dbo.role_permissions (role_id, permission_code)
SELECT r.role_id, m.permission_code
FROM (VALUES
        ('PLATFORM_ADMIN', 'device.read'), ('PLATFORM_ADMIN', 'device.manage'), ('PLATFORM_ADMIN', 'track.read'),
        ('PLATFORM_ADMIN', 'trip.manage'), ('PLATFORM_ADMIN', 'driver.manage'), ('PLATFORM_ADMIN', 'alarm.read'),
        ('PLATFORM_ADMIN', 'alarm.handle'), ('PLATFORM_ADMIN', 'alarm.rule.manage'), ('PLATFORM_ADMIN', 'geofence.manage'),
        ('PLATFORM_ADMIN', 'video.live'), ('PLATFORM_ADMIN', 'video.playback'), ('PLATFORM_ADMIN', 'report.read'),
        ('PLATFORM_ADMIN', 'report.schedule'), ('PLATFORM_ADMIN', 'command.send'), ('PLATFORM_ADMIN', 'command.critical'),
        ('PLATFORM_ADMIN', 'group.write'), ('PLATFORM_ADMIN', 'renewal.manage'), ('PLATFORM_ADMIN', 'user.manage'),
        ('PLATFORM_ADMIN', 'role.manage'), ('PLATFORM_ADMIN', 'menu.manage'), ('PLATFORM_ADMIN', 'reference.manage'),
        ('PLATFORM_ADMIN', 'own.data.read'),
        ('DRIVER', 'own.data.read'), ('DRIVER', 'driver.app')) AS m(role_code, permission_code)
JOIN dbo.roles r ON r.code = m.role_code
WHERE NOT EXISTS (SELECT 1 FROM dbo.role_permissions rp
                  WHERE rp.role_id = r.role_id AND rp.permission_code = m.permission_code);

-- 3. Menus. menu_key is unique across both apps, so the driver's notifications item is driver_notifications.
INSERT INTO dbo.menu_items (menu_key, title, route_key, route_path, icon, required_permission_code, sort_order,
                            is_visible, is_active)
SELECT v.menu_key, v.title, v.route_key, v.route_path, v.icon, v.permission, v.sort_order, 1, 1
FROM (VALUES
        -- Web app: PLATFORM_ADMIN (fleet owner)
        ('dashboard',          'Fleet Overview',       'dashboard',          '/dashboard',          'layout-dashboard', 'device.read',     10),
        ('live_monitoring',    'Live Monitoring',      'live_monitoring',    '/live-monitoring',    'map-pin',          'device.read',     20),
        ('trips_tracking',     'Trips & Tracking',     'trips_tracking',     '/trips',              'route',            'track.read',      30),
        ('vehicles_assets',    'Vehicles & Assets',    'vehicles_assets',    '/vehicles',           'truck',            'device.read',     40),
        ('drivers',            'Drivers',              'drivers',            '/drivers',            'id-card',          'driver.manage',   50),
        ('alerts_events',      'Alerts & Events',      'alerts_events',      '/alerts',             'bell-ring',        'alarm.read',      60),
        ('safety_analytics',   'Safety Analytics',     'safety_analytics',   '/safety',             'shield-check',     'alarm.read',      70),
        ('geofences',          'Geofences',            'geofences',          '/geofences',          'hexagon',          'geofence.manage', 80),
        ('historical_video',   'Historical Video',     'historical_video',   '/video',              'video',            'video.playback',  90),
        ('dispatch_workforce', 'Dispatch & Workforce', 'dispatch_workforce', '/dispatch',           'calendar-clock',   'driver.manage',  100),
        ('fleet_ai_assistant', 'Fleet AI Assistant',   'fleet_ai_assistant', '/assistant',          'sparkles',         'device.read',    110),
        ('notifications',      'Notifications',        'notifications',      '/notifications',      'inbox',            'device.read',    120),
        ('profile_settings',   'Profile & Settings',   'profile_settings',   '/settings',           'settings',         'device.read',    130),
        ('global_search',      'Global Search',        'global_search',      '/search',             'search',           'device.read',    140),
        -- Driver app: DRIVER
        ('my_work',              'My Work',            'my_work',              '/driver/work',          'clipboard-list',  'driver.app', 10),
        ('my_shifts',            'My Shifts',          'my_shifts',            '/driver/shifts',        'clock',           'driver.app', 20),
        ('my_leave',             'My Leave',           'my_leave',             '/driver/leave',         'calendar-off',    'driver.app', 30),
        ('shift_checklist',      'Shift Checklist',    'shift_checklist',      '/driver/checklist',     'list-checks',     'driver.app', 40),
        ('my_safety',            'My Safety',          'my_safety',            '/driver/safety',        'shield',          'driver.app', 50),
        ('driver_notifications', 'Notifications',      'driver_notifications', '/driver/notifications', 'inbox',           'driver.app', 60),
        ('my_profile',           'My Profile',         'my_profile',           '/driver/profile',       'user',            'driver.app', 70)
     ) AS v(menu_key, title, route_key, route_path, icon, permission, sort_order)
WHERE NOT EXISTS (SELECT 1 FROM dbo.menu_items m WHERE m.menu_key = v.menu_key);
