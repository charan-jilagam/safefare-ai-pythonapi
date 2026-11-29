from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db
from app.main import create_app
from tests.test_monitor import headers

B = "/safe-fare/api/v1/users"


def _setup(seeded):
    with db.transaction() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('user.read','','TENANT'), ('user.create','','TENANT'), "
                       "('user.update','','TENANT'), ('user.delete','','TENANT')"))
    cl = TestClient(create_app(start_pollers=False))
    return cl, headers(cl)


def test_user_lifecycle(seeded):
    cl, h = _setup(seeded)
    body = {"displayName": "Dina", "email": "dina@acme.test", "password": "Abcd1234xyz", "roleId": 2}
    assert cl.post(B, json={**body, "email": None}, headers=h).status_code == 400   # contact required
    assert cl.post(B, json={**body, "password": "short"}, headers=h).status_code == 400
    r = cl.post(B, json=body, headers=h)
    assert r.status_code == 201, r.text
    uid = r.json()["data"]["id"]
    assert r.json()["data"]["role"]["code"] == "VIEWER" and r.json()["data"]["parentUserId"] == 1
    lst = cl.get(f"{B}?keyword=dina", headers=h).json()
    assert lst["total"] == 1 and lst["data"][0]["locked"] is False
    tree = cl.get(f"{B}/tree", headers=h).json()["data"]
    assert tree[0]["children"][0]["displayName"] == "Dina"
    upd = {"displayName": "Dina K", "email": "dina@acme.test", "roleId": 2, "parentUserId": None}
    assert cl.put(f"{B}/{uid}", json=upd, headers=h).json()["data"]["displayName"] == "Dina K"
    assert cl.put(f"{B}/{uid}", json={**upd, "parentUserId": uid}, headers=h).status_code == 400   # cycle
    assert cl.patch(f"{B}/{uid}/status", json={"status": "DISABLED"}, headers=h).json()["data"]["status"] == "DISABLED"
    assert cl.patch(f"{B}/1/status", json={"status": "DISABLED"}, headers=h).status_code == 409    # self
    assert cl.post(f"{B}/{uid}/password", json={"newPassword": "Zzzz9999xyz"}, headers=h).status_code == 200
    assert cl.post(f"{B}/{uid}/unlock", headers=h).status_code == 200
    assert cl.delete(f"{B}/1", headers=h).status_code == 409
    assert cl.delete(f"{B}/{uid}", headers=h).status_code == 200
    assert cl.get(f"{B}/{uid}", headers=h).status_code == 404
