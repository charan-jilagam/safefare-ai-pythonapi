from fastapi.testclient import TestClient
from sqlalchemy import text

from app.common import times
from app.main import create_app
from tests.test_monitor import headers

B = "/safe-fare/api/v1"


def _seed(eng):
    now = times.to_db(times.now())
    with eng.begin() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('alarm.read','','TENANT'), ('alarm.handle','','TENANT')"))
        c.execute(text("INSERT INTO dbo.alarm_types (id, code, label, category, default_severity, is_active) VALUES "
                       "(7,'DROWSY','Drowsy',1,1,1), (30,'OVERSPEED','Overspeed',3,3,1)"))
        c.execute(text("INSERT INTO dbo.drivers (tenant_id, name) VALUES (1, 'Ravi')"))
        c.execute(text("INSERT INTO dbo.device_driver_assignments (tenant_id, device_id, driver_id, assigned_from) "
                       "VALUES (1, 1, 1, '2020-01-01 00:00:00')"))
        for vid, ty, sev in (("A1", 7, 1), ("A2", 7, 1), ("A3", 30, 3)):
            c.execute(text("INSERT INTO dbo.alarms (tenant_id, device_id, alarm_type_id, vendor_alarm_id, alarm_time, severity, "
                           "ingested_at) VALUES (1, 1, :ty, :v, :now, :sev, :now)"), {"ty": ty, "v": vid, "now": now, "sev": sev})


def test_alert_search_ranking_and_workflow(with_devices):
    _seed(with_devices)
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    r = cl.get(f"{B}/alerts?kind=AI", headers=h).json()
    assert r["total"] == 2 and r["data"][0]["driverName"] == "Ravi" and r["data"][0]["kind"] == "AI"
    assert cl.get(f"{B}/alerts?keyword=overspeed", headers=h).json()["total"] == 1
    assert cl.get(f"{B}/alerts?status=BOGUS", headers=h).status_code == 400
    rk = cl.get(f"{B}/alerts/ranking?includeZero=true", headers=h).json()["data"]
    assert rk["totalDetections"] == 3 and rk["items"][0]["alarmName"] == "Drowsy" and rk["items"][0]["detections"] == 2
    assert rk["items"][0]["percent"] == 66.7 and rk["items"][0]["vehicles"] == 1
    a1 = r["data"][0]["id"]
    d = cl.post(f"{B}/alerts/{a1}/acknowledge", json={"note": "seen"}, headers=h).json()["data"]
    assert d["alert"]["handlingStatus"] == "ACKNOWLEDGED" and d["actions"][0]["actionType"] == "ACKNOWLEDGE"
    assert cl.post(f"{B}/alerts/{a1}/acknowledge", headers=h).status_code == 409        # needs NEW
    d = cl.post(f"{B}/alerts/{a1}/assign", json={"assigneeUserId": 1}, headers=h).json()["data"]
    assert d["alert"]["handlingStatus"] == "IN_PROGRESS" and d["alert"]["assigneeUserId"] == 1
    assert cl.post(f"{B}/alerts/{a1}/assign", json={"assigneeUserId": 99}, headers=h).status_code == 400
    assert cl.post(f"{B}/alerts/{a1}/resolve", json={"outcome": "NOPE"}, headers=h).status_code == 400
    d = cl.post(f"{B}/alerts/{a1}/resolve", json={"outcome": "TEST"}, headers=h).json()["data"]
    assert d["alert"]["handlingStatus"] == "RESOLVED" and d["alert"]["handlingOutcome"] == "TEST"
    assert cl.post(f"{B}/alerts/{a1}/reopen", headers=h).json()["data"]["alert"]["handlingStatus"] == "ACKNOWLEDGED"
    assert cl.post(f"{B}/alerts/{a1}/comments", json={"note": "hi"}, headers=h).status_code == 200
    assert cl.get(f"{B}/alerts/9999", headers=h).status_code == 404
    assert cl.get(f"{B}/alerts?openOnly=true", headers=h).json()["total"] == 3
    m = cl.get(f"{B}/devices/1/event-markers", headers=h).json()
    assert m["total"] == 3


def test_high_priority_steps(with_devices):
    _seed(with_devices)
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    aid = cl.get(f"{B}/alerts?kind=AI", headers=h).json()["data"][0]["id"]
    s = cl.get(f"{B}/alerts/{aid}/high-priority-steps", headers=h).json()["data"]
    assert s["nextStep"] == 1 and len(s["steps"]) == 5
    assert cl.post(f"{B}/alerts/{aid}/high-priority-steps", json={"stepNo": 2}, headers=h).status_code == 409
    s = cl.post(f"{B}/alerts/{aid}/high-priority-steps", json={"stepNo": 1}, headers=h).json()["data"]
    assert s["handlingStatus"] == "ACKNOWLEDGED" and s["nextStep"] == 2
    for n in (2, 3, 4):
        cl.post(f"{B}/alerts/{aid}/high-priority-steps", json={"stepNo": n}, headers=h)
    assert cl.post(f"{B}/alerts/{aid}/high-priority-steps", json={"stepNo": 5}, headers=h).status_code == 400
    s = cl.post(f"{B}/alerts/{aid}/high-priority-steps", json={"stepNo": 5, "outcome": "CONFIRMED_ALARM"}, headers=h).json()["data"]
    assert s["handlingStatus"] == "RESOLVED" and s["nextStep"] is None and s["completed"] == 5
