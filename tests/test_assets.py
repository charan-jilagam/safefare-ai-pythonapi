import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import create_app
from tests.test_monitor import headers, install

B = "/safe-fare/api/v1"


def test_group_create_list_and_local_fallback(seeded):
    with seeded.begin() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('group.read','','TENANT'), ('group.create','','TENANT'), "
                       "('group.update','','TENANT'), ('group.delete','','TENANT')"))
    state = {"groups": []}

    def vendor(req: httpx.Request):
        p = req.url.path
        if p.endswith("/group/add"):
            state["groups"].append({"groupId": 77, "groupName": "North", "email": "n@x.io", "phone": None})
            return httpx.Response(200, json={"code": 200, "msg": "ok", "data": None})
        if p.endswith("/group/list"):
            if state["down"]:
                return httpx.Response(200, json={"code": 503, "msg": "Rate limit exceeded. Please retry in 5 seconds."})
            return httpx.Response(200, json={"code": 200, "msg": "ok", "data": state["groups"]})
        return httpx.Response(200, json={"code": 200, "data": None})
    state["down"] = False
    install(vendor)
    c = TestClient(create_app(start_pollers=False))
    h = headers(c)
    r = c.post(f"{B}/groups", json={"name": "North", "email": "n@x.io"}, headers=h)
    assert r.status_code in (200, 201), r.text
    body = r.json()
    assert body["data"]["name"] == "North"
    state["down"] = True
    lst = c.get(f"{B}/groups", headers=h).json()
    assert lst["extend"]["source"] == "LOCAL" and lst["data"][0]["name"] == "North"
    assert c.post(f"{B}/groups", json={"name": ""}, headers=h).status_code == 400
