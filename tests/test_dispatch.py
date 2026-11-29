import datetime as dt

from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db
from app.main import create_app
from app.modules import dispatch_gps as gps
from tests.test_monitor import headers

B = "/safe-fare/api/v1"
PERMS = ["dispatch.read", "dispatch.create", "dispatch.update", "workforce.read", "workforce.create", "workforce.update",
         "own.data.read", "driver.app.profile.read", "driver.app.profile.update", "driver.app.work.read",
         "driver.app.work.respond", "driver.app.work.execute", "driver.app.swap.create", "driver.app.shift.read",
         "driver.app.shift.start", "driver.app.shift.end", "driver.app.leave.read", "driver.app.leave.create",
         "driver.app.leave.cancel", "driver.app.checklist.read", "driver.app.checklist.submit", "driver.app.safety.read"]


def _utc():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0, tzinfo=None)


def iso(d):
    return d.isoformat() + "Z"


def setup(with_devices):
    with db.transaction() as c:
        for p in PERMS:
            c.execute(text("INSERT INTO dbo.permissions VALUES (:p,'','TENANT')"), {"p": p})
        c.execute(text("INSERT INTO dbo.drivers (tenant_id, user_id, name, status, licence_no, licence_expires_on) VALUES "
                       "(1, 1, 'Dan', 'ACTIVE', 'L1', '2099-01-01'), (1, NULL, 'Eve', 'ACTIVE', 'L2', '2099-01-01')"))
    cl = TestClient(create_app(start_pollers=False))
    return cl, headers(cl)


def driver_headers(cl):
    """A VIEWER-role user (ADMIN never gets driver.app) that holds the driver-app permissions and is driver #1."""
    from app.security import passwords
    with db.transaction() as c:
        c.execute(text("INSERT INTO dbo.users (tenant_id, email, display_name, password_hash, role_id) "
                       "VALUES (1, 'dan@acme.test', 'Dan', :h, 2)"), {"h": passwords.hash_password("Passw0rd!!x")})
        uid = c.execute(text("SELECT id FROM dbo.users WHERE email = 'dan@acme.test'")).scalar()
        c.execute(text("UPDATE dbo.drivers SET user_id = :u WHERE id = 1"), {"u": uid})
        for p in PERMS + ["driver.app"]:
            c.execute(text("INSERT INTO dbo.role_permissions VALUES (1, 2, :p)"), {"p": p})
    r = cl.post(f"{B}/auth/login", json={"tenantCode": "ACME", "login": "dan@acme.test", "password": "Passw0rd!!x"})
    return {"Authorization": f"Bearer {r.json()['data']['accessToken']}"}


def body(start, hours=2, **kw):
    d = {"deviceId": 1, "driverId": 1, "title": "Airport run", "scheduledStart": iso(start),
         "scheduledEnd": iso(start + dt.timedelta(hours=hours))}
    d.update(kw)
    return d


def test_dispatch_lifecycle_and_conflicts(with_devices):
    cl, h = setup(with_devices)
    t0 = _utc() + dt.timedelta(days=1)
    chk = cl.post(f"{B}/dispatches/check", json=body(t0), headers=h)
    assert chk.status_code == 200 and chk.json()["data"]["ok"] is True
    assert cl.post(f"{B}/dispatches", json=body(t0, hours=0), headers=h).status_code == 400
    assert cl.post(f"{B}/dispatches", json=body(t0, originLat=1.0), headers=h).status_code == 400
    a = cl.post(f"{B}/dispatches", json=body(t0), headers=h)
    assert a.status_code == 201, a.text
    did = a.json()["data"]["id"]
    assert a.json()["data"]["status"] == "ASSIGNED" and a.json()["data"]["gpsStatus"] == "NO_LOCATION"
    # same driver / same vehicle overlapping -> blocked
    r = cl.post(f"{B}/dispatches", json=body(t0 + dt.timedelta(hours=1)), headers=h)
    assert r.status_code == 409 and "DRIVER_DOUBLE_BOOKED" in r.json()["msg"]
    r = cl.post(f"{B}/dispatches", json=body(t0 + dt.timedelta(hours=1), driverId=2), headers=h)
    assert r.status_code == 409 and "VEHICLE_DOUBLE_BOOKED" in r.json()["msg"]
    assert cl.post(f"{B}/dispatches", json=body(t0, driverId=99), headers=h).status_code == 400
    # list + get + verification
    assert cl.get(f"{B}/dispatches?from={iso(t0 - dt.timedelta(hours=1))}&to={iso(t0 + dt.timedelta(days=1))}",
                  headers=h).json()["total"] == 1
    assert cl.get(f"{B}/dispatches/{did}", headers=h).json()["data"]["driverName"] == "Dan"
    v = cl.get(f"{B}/dispatches/{did}/verification", headers=h).json()["data"]
    codes = {c["code"]: c for c in v["checks"]}
    assert codes["DRIVER_ACCEPTED"]["passed"] is False and codes["READINESS_CHECKLIST"]["passed"] is False
    assert v["ready"] is True
    # edit -> reassign to Eve, notifications reset
    up = cl.put(f"{B}/dispatches/{did}", json=body(t0, driverId=2, title="Airport run 2"), headers=h)
    assert up.status_code == 200 and up.json()["data"]["driverName"] == "Eve"
    # swap flow
    s = cl.post(f"{B}/dispatches/{did}/swap-requests", json={"toDriverId": 1, "reason": "sick"}, headers=h)
    assert s.status_code == 201, s.text
    sid = s.json()["data"]["id"]
    assert cl.post(f"{B}/dispatches/{did}/swap-requests", json={}, headers=h).status_code == 409
    assert cl.get(f"{B}/swap-requests?status=PENDING", headers=h).json()["total"] == 1
    ap = cl.post(f"{B}/swap-requests/{sid}/approve", headers=h)
    assert ap.status_code == 200 and ap.json()["data"]["status"] == "APPROVED"
    assert cl.get(f"{B}/dispatches/{did}", headers=h).json()["data"]["driverId"] == 1
    assert cl.post(f"{B}/swap-requests/{sid}/reject", headers=h).status_code == 409
    # cancel
    c = cl.post(f"{B}/dispatches/{did}/cancel", json={"reason": "no show"}, headers=h)
    assert c.status_code == 200 and c.json()["data"]["status"] == "CANCELLED" and c.json()["data"]["cancelReason"] == "no show"
    assert cl.put(f"{B}/dispatches/{did}", json=body(t0), headers=h).status_code == 409
    assert cl.get(f"{B}/dispatches/999", headers=h).status_code == 404


def test_leave_blocks_dispatch_and_workforce(with_devices):
    cl, h = setup(with_devices)
    today = dt.datetime.now(dt.timezone.utc).date()
    day = today + dt.timedelta(days=3)
    lv = {"driverId": 1, "leaveType": "SICK", "startDate": day.isoformat(), "endDate": (day + dt.timedelta(days=1)).isoformat()}
    r = cl.post(f"{B}/leave-requests", json=lv, headers=h)
    assert r.status_code == 201, r.text
    lid = r.json()["data"]["id"]
    assert cl.post(f"{B}/leave-requests", json=lv, headers=h).status_code == 409
    assert cl.post(f"{B}/leave-requests", json={**lv, "startDate": "2020-01-01", "endDate": "2020-01-02"}, headers=h).status_code == 400
    t0 = dt.datetime.combine(day, dt.time(9, 0))
    cl.post(f"{B}/dispatches", json=body(t0), headers=h)  # pending leave is only a warning
    assert cl.get(f"{B}/leave-requests?status=PENDING", headers=h).json()["data"][0]["affectedDispatchIds"]
    a = cl.post(f"{B}/leave-requests/{lid}/approve", json={"note": "ok"}, headers=h)
    assert a.json()["data"]["status"] == "APPROVED"
    assert cl.post(f"{B}/leave-requests/{lid}/reject", headers=h).status_code == 409
    blocked = cl.post(f"{B}/dispatches", json=body(t0 + dt.timedelta(hours=4), driverId=1, deviceId=2), headers=h)
    assert blocked.status_code == 409 and "DRIVER_ON_LEAVE" in blocked.json()["msg"]
    av = cl.get(f"{B}/drivers/availability?date={day.isoformat()}", headers=h).json()["data"]
    st = {d["name"]: d["status"] for d in av["drivers"]}
    assert st == {"Dan": "ON_LEAVE", "Eve": "AVAILABLE"} and av["counts"]["TOTAL"] == 2 and av["counts"]["ON_LEAVE"] == 1
    assert len(cl.get(f"{B}/checklist-template", headers=h).json()["data"]) == 12


def test_driver_app_flow(with_devices):
    cl, h = setup(with_devices)
    now = _utc()
    did = cl.post(f"{B}/dispatches", json=body(now + dt.timedelta(minutes=5)), headers=h).json()["data"]["id"]
    dh = driver_headers(cl)
    D = f"{B}/driver"
    me = cl.get(f"{D}/me", headers=dh)
    assert me.status_code == 200 and me.json()["data"]["name"] == "Dan"
    p = cl.patch(f"{D}/me", json={"phone": "555-1"}, headers=dh).json()["data"]
    assert p["phone"] == "555-1" and p["name"] == "Dan"
    ov = cl.get(f"{D}/assignment", headers=dh).json()["data"]
    assert ov["nextTrip"]["id"] == did and ov["activeTrip"] is None and ov["currentShift"] is None
    assert cl.post(f"{D}/dispatches/{did}/start", headers=dh).status_code == 409   # must accept first
    assert cl.post(f"{D}/dispatches/{did}/accept", headers=dh).json()["data"]["status"] == "ACCEPTED"
    # shift + checklist
    sh = cl.post(f"{D}/shifts/start", json={"deviceId": 1, "odometerKm": 100}, headers=dh)
    assert sh.status_code == 201 and sh.json()["data"]["open"] is True
    assert cl.post(f"{D}/shifts/start", headers=dh).status_code == 409
    items = [{"key": k, "passed": True} for k in [i["key"] for i in cl.get(f"{D}/checklist-template", headers=dh).json()["data"]]]
    assert cl.post(f"{D}/checklists", json={"items": items[:-1]}, headers=dh).status_code == 400
    items[2]["passed"] = False   # TYRES (critical)
    ck = cl.post(f"{D}/checklists", json={"items": items, "dispatchId": did}, headers=dh)
    assert ck.status_code == 201, ck.text
    assert ck.json()["data"]["criticalFailed"] is True and ck.json()["data"]["failedCount"] == 1
    v = cl.get(f"{B}/dispatches/{did}/verification", headers=h).json()["data"]
    assert v["ready"] is False   # critical failure blocks
    assert cl.get(f"{B}/checklists", headers=h).json()["total"] == 1
    # trip start/complete
    st = cl.post(f"{D}/dispatches/{did}/start", headers=dh)
    assert st.json()["data"]["status"] == "IN_PROGRESS" and st.json()["data"]["driverStartedAt"]
    assert cl.get(f"{D}/assignment", headers=dh).json()["data"]["activeTrip"]["id"] == did
    assert cl.post(f"{D}/dispatches/{did}/complete", headers=dh).json()["data"]["status"] == "COMPLETED"
    end = cl.post(f"{D}/shifts/end", json={"odometerKm": 90}, headers=dh)
    assert end.status_code == 400
    end = cl.post(f"{D}/shifts/end", json={"odometerKm": 130}, headers=dh).json()["data"]
    assert end["open"] is False and float(end["distanceKm"]) == 30
    wh = cl.get(f"{D}/working-hours", headers=dh).json()["data"]
    assert wh["summary"]["shiftCount"] == 1 and wh["current"] is None
    # leave from the driver app
    day = (dt.datetime.now(dt.timezone.utc).date() + dt.timedelta(days=10)).isoformat()
    lr = cl.post(f"{D}/leave-requests", json={"leaveType": "ANNUAL", "startDate": day, "endDate": day}, headers=dh)
    assert lr.status_code == 201
    assert cl.get(f"{D}/leave-requests", headers=dh).json()["total"] == 1
    assert cl.post(f"{D}/leave-requests/{lr.json()['data']['id']}/cancel", headers=dh).json()["data"]["status"] == "CANCELLED"


def test_driver_app_requires_driver_profile(with_devices):
    cl, h = setup(with_devices)
    assert cl.get(f"{B}/driver/me", headers=h).status_code == 403          # ADMIN never holds driver.app
    dh = driver_headers(cl)
    with db.transaction() as c:
        c.execute(text("UPDATE dbo.drivers SET user_id = NULL"))
    assert cl.get(f"{B}/driver/me", headers=dh).status_code == 403          # not linked to a driver profile


# ---- GPS detectors ------------------------------------------------------------------------------------------------
def _pts(coords, start, step_s=30, speed=None):
    return [gps.Point(start + dt.timedelta(seconds=i * step_s), lat, lon, speed) for i, (lat, lon) in enumerate(coords)]


def test_departure_and_arrival_detectors():
    p = gps.Props()
    origin = gps.Zone(12.0, 77.0, 150, 50)
    t0 = dt.datetime(2030, 1, 1, 8, 0, tzinfo=dt.timezone.utc)
    at_origin = [(12.0, 77.0)] * 6                                            # 3 min dwelling at origin
    away = [(12.0 + 0.0015 * i, 77.0) for i in range(1, 20)]                  # ~167 m per 30 s = 20 km/h northwards
    pts = _pts(at_origin + away, t0, speed=20.0)
    dep = gps.detect_departure(pts, origin, t0 - dt.timedelta(minutes=30), t0 + dt.timedelta(hours=3), p)
    assert dep.state == "DEPARTED" and dep.departed_at > t0
    # never left
    assert gps.detect_departure(_pts(at_origin, t0, speed=0.0), origin, t0, t0 + dt.timedelta(hours=1), p).state == "AT_ORIGIN"
    # GPS jitter: one far point then back -> no departure
    jitter = _pts(at_origin + [(12.01, 77.0)] + at_origin, t0, speed=0.0)
    assert gps.detect_departure(jitter, origin, t0, t0 + dt.timedelta(hours=1), p).state != "DEPARTED"
    # arrival: away, then inside destination for >5 min
    dest = gps.Zone(12.1, 77.0, 150, 50)
    trip = _pts([(12.0, 77.0)] * 2 + [(12.1, 77.0)] * 14, t0, speed=0.0)
    arr = gps.detect_arrival(trip, dest, t0 + dt.timedelta(hours=1), p)
    assert arr.state == "ARRIVED" and arr.entered_at == t0 + dt.timedelta(seconds=60)
    short = _pts([(12.0, 77.0)] * 2 + [(12.1, 77.0)] * 3, t0, speed=0.0)
    assert gps.detect_arrival(short, dest, t0 + dt.timedelta(minutes=3), p).state == "ARRIVING"
    assert gps.detect_arrival(_pts([(12.1, 77.0)] * 20, t0), dest, t0 + dt.timedelta(hours=1), p).state == "NONE"  # never away


def test_gps_runner_auto_starts_and_completes(with_devices):
    cl, h = setup(with_devices)
    now = _utc().replace(second=0)
    start = now - dt.timedelta(minutes=10)
    b = body(start, hours=2, originLat=12.0, originLon=77.0, destinationLat=12.1, destinationLon=77.0)
    did = cl.post(f"{B}/dispatches", json=b, headers=h).json()["data"]["id"]
    assert cl.get(f"{B}/dispatches/{did}", headers=h).json()["data"]["gpsStatus"] == "PENDING"
    with db.transaction() as c:
        t = now - dt.timedelta(minutes=30)
        for i in range(6):   # dwell at origin
            c.execute(text("INSERT INTO dbo.device_positions (tenant_id, device_id, device_time, lat, lon, speed_kmh) "
                           "VALUES (1, 1, :t, 12.0, 77.0, 0)"), {"t": t + dt.timedelta(seconds=30 * i)})
        t += dt.timedelta(minutes=3)
        for i in range(1, 20):   # drive north out of the zone
            c.execute(text("INSERT INTO dbo.device_positions (tenant_id, device_id, device_time, lat, lon, speed_kmh) "
                           "VALUES (1, 1, :t, :la, 77.0, 20)"), {"t": t + dt.timedelta(seconds=30 * i), "la": 12.0 + 0.0015 * i})
    assert gps.run_once(now) >= 1
    d = cl.get(f"{B}/dispatches/{did}", headers=h).json()["data"]
    assert d["status"] == "IN_PROGRESS" and d["startMethod"] == "GPS_AUTO" and d["systemStartedAt"]
    # arrive and dwell inside the destination
    with db.transaction() as c:
        t = now - dt.timedelta(minutes=8)
        for i in range(14):
            c.execute(text("INSERT INTO dbo.device_positions (tenant_id, device_id, device_time, lat, lon, speed_kmh) "
                           "VALUES (1, 1, :t, 12.1, 77.0, 0)"), {"t": t + dt.timedelta(seconds=30 * i)})
    assert gps.run_once(now) >= 1
    d = cl.get(f"{B}/dispatches/{did}", headers=h).json()["data"]
    assert d["status"] == "COMPLETED" and d["completionMethod"] == "GPS_AUTO" and d["gpsStatus"] == "ARRIVED"
    # the driver tapping start/complete afterwards only records their own timestamps
    D = f"{B}/driver"
    assert cl.post(f"{D}/dispatches/{did}/complete", headers=driver_headers(cl)).json()["data"]["driverCompletedAt"]
