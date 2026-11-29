from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import create_app
from tests.test_monitor import headers

B = "/safe-fare/api/v1/alarm-rules"


def test_alarm_rule_crud_and_validation(seeded):
    with seeded.begin() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('alarm.rule.read','','TENANT'), ('alarm.rule.create','','TENANT'), "
                       "('alarm.rule.update','','TENANT'), ('alarm.rule.delete','','TENANT')"))
        c.execute(text("INSERT INTO dbo.alarm_types (id, code, label, category, default_severity, is_active) VALUES "
                       "(7,'DROWSY','Drowsy',1,2,1), (8,'PHONE','Phone',1,2,1)"))
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    req = {"name": "Hide phone", "handlingMode": "HIDE", "alarmTypeIds": [7, 8, 7]}
    r = cl.post(B, json=req, headers=h)
    assert r.status_code == 201, r.text
    d = r.json()["data"]
    assert [t["label"] for t in d["alarmTypes"]] == ["Drowsy", "Phone"] and d["priority"] == 100 and d["popupEnabled"] is True
    rid = d["id"]
    assert cl.post(B, json={**req, "handlingMode": "PROCESS"}, headers=h).status_code == 400            # needs processMode
    assert cl.post(B, json={**req, "processMode": "AUTO"}, headers=h).status_code == 400                # only with PROCESS
    assert cl.post(B, json={**req, "handlingMode": "PROCESS", "processMode": "MANUAL", "autoOutcome": "TEST"}, headers=h).status_code == 400
    assert cl.post(B, json={**req, "alarmTypeIds": [999]}, headers=h).status_code == 400
    assert cl.post(B, json={**req, "groupId": 42}, headers=h).status_code == 400
    ok = cl.post(B, json={**req, "name": "Auto", "handlingMode": "PROCESS", "processMode": "AUTO", "autoOutcome": "TEST",
                          "priority": 5}, headers=h)
    assert ok.status_code == 201
    lst = cl.get(B, headers=h).json()
    assert lst["total"] == 2 and lst["data"][0]["name"] == "Auto"                                         # priority 5 first
    assert cl.get(f"{B}?handlingMode=PROCESS", headers=h).json()["total"] == 1
    u = cl.put(f"{B}/{rid}", json={**req, "name": "Renamed", "alarmTypeIds": [8], "enabled": False}, headers=h).json()["data"]
    assert u["name"] == "Renamed" and u["enabled"] is False and [t["id"] for t in u["alarmTypes"]] == [8]
    assert cl.delete(f"{B}/{rid}", headers=h).status_code == 200
    assert cl.get(f"{B}/{rid}", headers=h).status_code == 404
