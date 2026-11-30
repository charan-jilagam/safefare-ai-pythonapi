# Port status (Java → Python)

| Area | Java | Status |
|---|---|---|
| Config, DB access, error codes, envelope, time zones, paging | common/* | ✅ done |
| JWT + RBAC + tenant context (X-Tenant-Id, platform all-tenants reads) | security/* | ✅ done |
| Vendor client + status model + vendor-first policy + all BSJ endpoints | vendor/* | ✅ done |
| Auth: login / refresh (rotation + reuse detection) / logout, lockout | auth/* | ✅ done |
| /me: profile, password, menus, permissions, preferences | user/Me*, menu/Screen* | ✅ done |
| Realtime monitor (3.1) + realtime poller | monitor/MonitorService, polling | ✅ done |
| Track playback (3.2) | monitor/TrackService | ✅ done, tested |
| Groups (create/list/fallback tested); devices, transfer, asset tree, renewals (written, NOT yet tested) | asset/* | 🟡 |
| Vendor users | vendoruser/* | 🟡 written, not tested |
| Alarms (AI + routine + recent), alarm poller, new-alarm notifications | alarm/*, polling | ✅ done (AI path + poller tested; routine paths share code, not separately tested) |
| Alerts: search, ranking, workflow, 5-step flow, event markers | alert/* | ✅ done, tested |
| Reference data + static status catalog | reference/* | ✅ done, tested |
| Users, roles, permission catalog, role-menu grid, menus admin, platform tenants | user/*, role/*, menu/*, platform/* | ✅ done, tested (SQLite stand-in) |
| Trips CRUD/summary/route + trip builder + trip poller | trip/* | ✅ done, tested |
| Drivers + assignments, vehicles, maintenance reminders | driver/*, vehicle/*, maintenance/* | ✅ done, tested (SQLite stand-in) |
| Dispatch (CRUD, conflict checks, verification, swaps), workforce (leave, shifts, checklists, availability), driver app, GPS auto start/complete + `dispatch-gps` poller (`FLEET_DISPATCH_GPS_ENABLED=true`, off by default like Java) | dispatch/*, driverapp/*, workforce/* | ✅ done, tested (SQLite stand-in). |
| Sensors, BMS, passenger ledger, stop visits | sensor/* (2910 lines) | ⏳ |
| Geofences (vendor /path/*) + events + summary | geofence/* | ✅ done, tested (voice broadcasts: VOICE mode needs custom_voices rows; voice module not ported yet) |
| Alarm rules | alarmrule/* | ✅ done, tested |
| Safety: analytics, heatmap, false positives, vehicle/driver scores, driver events + driver-app safety/poll | safety/*, driverapp | ✅ done, tested (SQLite stand-in) |
| Dashboard (overview, fleet health, trends, vehicle summary), mobile app API, assistant (rule based), global search | dashboard/*, mobile/*, assistant/*, search/* | ✅ done, tested (SQLite stand-in) |
| Reports (+ Excel/PDF export) | report/* (3887 lines) | ⏳ |
| Notifications + push tokens | notification/* | ✅ done, tested |
| Audit log API | audit/AuditController | ✅ done, tested |
| Commands (29 types, send, result refresh, 8.1 properties, 8.30 pass-through) | command/* | ✅ done, tested |
| Video: recordings, calendar, export jobs (+ export poller), SDK token, embed | video/*, VendorPoller.pollExports | ✅ done, tested |
| Custom voices (list, upload WAV, fence voices) | voice/* | ✅ done, tested (geofence VOICE mode now has its voice rows) |

Porting recipe for each remaining module (keeps behaviour identical):
1. `modules/<name>.py` with an `APIRouter(prefix="/api/v1/...")`; endpoints are plain `def` (run in the thread pool).
2. Permission: `Depends(require("device.read"))` ← the controller's `@PreAuthorize`.
3. SQL: copy the repository's native SQL / JPQL into `db.rows(...)` with `:named` params; scope by `me.tenant_id`
   (`0` = all tenants for platform admins).
4. Vendor reads go through `vendor.first.read(...)`; vendor writes through `require_write_success(...)` *before* any
   local change.
5. Register the router in `app/main.py` and add a test next to `tests/test_monitor.py`.
