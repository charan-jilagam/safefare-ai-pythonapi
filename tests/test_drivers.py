import datetime as dt

from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db
from app.main import create_app
from tests.test_monitor import headers

B = "/safe-fare/api/v1"


def test_driver_crud_and_assignments(with_devices):
    with db.transaction() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('driver.read','','TENANT'), ('driver.create','','TENANT'), "
                       "('driver.update','','TENANT'), ('driver.delete','','TENANT')"))
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    soon = (dt.datetime.now(dt.timezone.utc).date() + dt.timedelta(days=10)).isoformat()
    r = cl.post(f"{B}/drivers", json={"name": " Ravi ", "licenceNo": "L1", "licenceExpiresOn": soon, "phone": "999"}, headers=h)
    assert r.status_code == 201, r.text
    d = r.json()["data"]
    assert d["name"] == "Ravi" and d["licence"]["status"] == "EXPIRING" and d["gender"] == "U"
    did = d["id"]
    assert cl.post(f"{B}/drivers", json={"name": "X", "userId": 999}, headers=h).status_code == 400
    assert cl.post(f"{B}/drivers", json={"name": "X", "userId": 1}, headers=h).status_code == 201
    assert cl.post(f"{B}/drivers", json={"name": "Y", "userId": 1}, headers=h).status_code == 409
    assert cl.get(f"{B}/drivers?keyword=rav", headers=h).json()["total"] == 1
    assert [x["id"] for x in cl.get(f"{B}/drivers/licence-expiries?withinDays=30", headers=h).json()["data"]] == [did]
    assert cl.put(f"{B}/drivers/{did}", json={"name": "Ravi K", "status": "ACTIVE"}, headers=h).json()["data"]["name"] == "Ravi K"
    # assignments
    a = cl.post(f"{B}/drivers/{did}/assignments", json={"deviceId": 1}, headers=h)
    assert a.status_code == 201 and a.json()["data"]["active"] is True
    aid = a.json()["data"]["id"]
    assert cl.post(f"{B}/drivers/{did}/assignments", json={"deviceId": 1}, headers=h).json()["data"]["id"] == aid  # idempotent
    other = cl.post(f"{B}/drivers", json={"name": "Z"}, headers=h).json()["data"]["id"]
    assert cl.post(f"{B}/drivers/{other}/assignments", json={"deviceId": 1}, headers=h).status_code == 409   # overlap
    r = cl.post(f"{B}/drivers/{other}/assignments", json={"deviceId": 1, "replaceCurrent": True}, headers=h)
    assert r.status_code == 201, r.text
    assert cl.get(f"{B}/drivers/{did}", headers=h).json()["data"]["currentAssignment"] is None
    assert len(cl.get(f"{B}/devices/1/driver-assignments", headers=h).json()["data"]) == 2
    assert cl.post(f"{B}/drivers/{other}/assignments/{r.json()['data']['id']}/end", headers=h).status_code == 200
    assert cl.post(f"{B}/drivers/{other}/assignments/{r.json()['data']['id']}/end", headers=h).status_code == 409
    assert cl.delete(f"{B}/drivers/{did}", headers=h).status_code == 200
    assert cl.get(f"{B}/drivers/{did}", headers=h).status_code == 404
