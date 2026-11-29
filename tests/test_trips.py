import datetime as dt

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.common import times
from app.main import create_app
from tests.test_monitor import headers

B = "/safe-fare/api/v1/trips"


def test_trip_crud_summary_route(with_devices):
    with with_devices.begin() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('trip.create','','TENANT'), ('trip.update','','TENANT'), "
                       "('trip.delete','','TENANT')"))
        c.execute(text("INSERT INTO dbo.drivers (tenant_id, name) VALUES (1, 'Ravi')"))
        for i in range(3):
            c.execute(text("INSERT INTO dbo.device_positions (tenant_id, device_id, device_time, lat, lon, speed_kmh) "
                           "VALUES (1, 1, :t, 12.9, 77.5, 30)"),
                      {"t": times.to_db(times.now() - dt.timedelta(hours=3) + dt.timedelta(minutes=i))})
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    start = (times.now() - dt.timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
    end = (times.now() - dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = {"deviceId": 1, "driverId": 1, "startTime": start, "endTime": end, "distanceKm": 12.5, "drivingSeconds": 3000,
            "idleSeconds": 600, "maxSpeedKmh": 70, "avgSpeedKmh": 40}
    r = cl.post(B, json=body, headers=h)
    assert r.status_code == 201, r.text
    t = r.json()["data"]["trip"]
    assert t["distanceKm"] == 12.5 and t["durationSeconds"] == 7200 and t["inProgress"] is False and t["driverName"] == "Ravi"
    tid = t["id"]
    open_trip = cl.post(B, json={"deviceId": 1, "startTime": start}, headers=h).json()["data"]["trip"]
    assert open_trip["inProgress"] is True
    assert cl.post(B, json={**body, "endTime": "2020-01-01T00:00:00Z"}, headers=h).status_code == 400
    assert cl.post(B, json={**body, "startTime": "2999-01-01T00:00:00Z", "endTime": None}, headers=h).status_code == 400
    assert cl.post(B, json={**body, "deviceId": 99}, headers=h).status_code == 400
    assert cl.post(B, json={**body, "driverId": 99}, headers=h).status_code == 400
    lst = cl.get(B, headers=h).json()
    assert lst["total"] == 2 and cl.get(f"{B}?deviceId=99", headers=h).json()["total"] == 0
    s = cl.get(f"{B}/summary", headers=h).json()["data"]
    assert s["tripCount"] == 2 and s["inProgressCount"] == 1 and s["totalDistanceKm"] == 12.5
    assert s["totalDrivingSeconds"] == 3000 and s["maxSpeedKmh"] == 70 and len(s["days"]) >= 1
    rt = cl.get(f"{B}/{tid}/route", headers=h).json()["data"]
    assert len(rt["points"]) == 3 and rt["truncated"] is False
    u = cl.put(f"{B}/{tid}", json={**body, "distanceKm": 20}, headers=h).json()["data"]["trip"]
    assert u["distanceKm"] == 20
    assert cl.delete(f"{B}/{tid}", headers=h).status_code == 200
    assert cl.get(f"{B}/{tid}", headers=h).status_code == 404
