import datetime as dt

from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db
from app.main import create_app
from tests.test_monitor import headers

B = "/safe-fare/api/v1/maintenance-reminders"


def test_maintenance(with_devices):
    with db.transaction() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('maintenance.read','','TENANT'), ('maintenance.create','','TENANT'), "
                       "('maintenance.update','','TENANT')"))
        c.execute(text("INSERT INTO dbo.device_latest_state (device_id, tenant_id, mileage_km) VALUES (1, 1, 990)"))
        c.execute(text("UPDATE dbo.devices SET insurance_due_at = :d WHERE id = 1"),
                  {"d": dt.datetime.utcnow() + dt.timedelta(days=3)})
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    assert cl.post(B, json={"deviceId": 1, "reminderType": "MILEAGE"}, headers=h).status_code == 400
    assert cl.post(B, json={"deviceId": 99, "reminderType": "SERVICE", "dueDate": "2030-01-01"}, headers=h).status_code == 400
    past = (dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=2)).isoformat()
    a = cl.post(B, json={"deviceId": 1, "reminderType": "SERVICE", "dueDate": past}, headers=h)
    assert a.status_code == 201, a.text
    assert a.json()["data"]["overdue"] is True and a.json()["data"]["daysLeft"] == -2
    m = cl.post(B, json={"deviceId": 1, "reminderType": "MILEAGE", "dueMileageKm": 1000}, headers=h).json()["data"]
    assert m["kmLeft"] == 10 and m["currentMileageKm"] == 990
    up = cl.get(f"{B}/upcoming?withinDays=7", headers=h).json()["data"]
    assert {u["kind"] for u in up} == {"SERVICE", "MILEAGE", "INSURANCE"}
    assert up[0]["daysLeft"] == -2 or up[0]["daysLeft"] is None or up[0]["kind"] == "SERVICE"
    assert cl.get(f"{B}?status=OPEN", headers=h).json()["total"] == 2
    rid = a.json()["data"]["id"]
    assert cl.post(f"{B}/{rid}/complete", headers=h).json()["data"]["status"] == "DONE"
    assert cl.post(f"{B}/{rid}/cancel", headers=h).status_code == 409
    assert cl.put(f"{B}/{rid}", json={"deviceId": 1, "reminderType": "SERVICE", "dueDate": past}, headers=h).status_code == 409
    assert cl.get(f"{B}/999", headers=h).status_code == 404
