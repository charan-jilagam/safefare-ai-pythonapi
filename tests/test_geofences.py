import json

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.common import times
from app.main import create_app
from tests.test_monitor import headers, install

B = "/safe-fare/api/v1/geofences"
PTS = [{"lat": 12.9, "lon": 77.5}, {"lat": 12.95, "lon": 77.6}, {"lat": 12.9, "lon": 77.7}]


def test_geofence_create_list_update_delete_and_events(with_devices):
    with with_devices.begin() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('geofence.read','','TENANT'), ('geofence.create','','TENANT'), "
                       "('geofence.update','','TENANT'), ('geofence.delete','','TENANT')"))
    state = {"fences": [], "added": None, "removed": []}
    path = {"pathId": 501, "pathName": "Depot", "pathType": 0, "ruleType": "3", "param": 0, "color": "2", "areaType": 1,
            "pointList": [{"pointId": i, "oriLat": p["lat"], "oriLon": p["lon"]} for i, p in enumerate(PTS)]}

    def vendor(req: httpx.Request):
        p = req.url.path
        if p.endswith("/path/add"):
            state["added"] = json.loads(req.content)
            state["fences"] = [path]
            return httpx.Response(200, json={"code": 200, "msg": "ok", "data": None})
        if p.endswith("/path/list"):
            return httpx.Response(200, json={"code": 200, "msg": "ok", "data": state["fences"]})
        if p.endswith("/path/one"):
            return httpx.Response(200, json={"code": 200, "msg": "ok", "data": state["fences"][0]})
        if p.endswith("/path/modify"):
            state["fences"] = [{**path, "pathName": json.loads(req.content)["pathName"]}]
            return httpx.Response(200, json={"code": 200, "msg": "ok", "data": None})
        if p.endswith("/path/remove"):
            state["removed"].append(req.url.params["ids"])
            return httpx.Response(200, json={"code": 200, "msg": "ok", "data": None})
        return httpx.Response(200, json={"code": 200, "data": None})
    install(vendor)
    c = TestClient(create_app(start_pollers=False))
    h = headers(c)
    req = {"name": "Depot", "shape": "AREA", "ruleTypes": [3], "ruleParam": 0, "points": PTS}
    r = c.post(B, json=req, headers=h)
    assert r.status_code == 201, r.text
    d = r.json()["data"]
    assert d["vendorPathId"] == 501 and d["color"] == "#43CF7C" and len(d["points"]) == 3 and d["ruleTypes"] == [3]
    assert state["added"]["pathType"] == 0 and state["added"]["ruleType"] == "3" and len(state["added"]["pointList"]) == 3
    gid = d["id"]
    lst = c.get(B, headers=h).json()
    assert lst["extend"]["source"] == "VENDOR" and lst["data"][0]["name"] == "Depot"
    assert c.get(f"{B}/{gid}", headers=h).json()["data"]["id"] == gid
    u = c.put(f"{B}/{gid}", json={**req, "name": "Depot 2"}, headers=h).json()["data"]
    assert u["name"] == "Depot 2"
    # validation
    assert c.post(B, json={**req, "ruleTypes": [1]}, headers=h).status_code == 400          # rule 1 is LINE-only
    assert c.post(B, json={**req, "ruleParam": None}, headers=h).status_code == 400
    assert c.post(B, json={**req, "points": PTS[:2]}, headers=h).status_code == 400
    assert c.post(B, json={**req, "bindType": "GROUP"}, headers=h).status_code == 400
    # events + summary
    with with_devices.begin() as conn:
        for ty in ("ENTER", "ENTER", "EXIT"):
            conn.execute(text("INSERT INTO dbo.geofence_events (tenant_id, geofence_id, device_id, event_type, event_time) "
                              "VALUES (1, :g, 1, :ty, :now)"), {"g": gid, "ty": ty, "now": times.to_db(times.now())})
    ev = c.get(f"{B}/events", headers=h).json()
    assert ev["total"] == 3 and ev["data"][0]["geofenceName"] == "Depot 2" and ev["data"][0]["deviceName"] == "bus-1"
    assert c.get(f"{B}/events/summary", headers=h).json()["data"]["byType"] == {
        "ENTER": 2, "EXIT": 1, "INCOMPLETE": 0, "OFFSET": 0, "OVERSPEED": 0}
    assert c.get(f"{B}/events?eventType=BAD", headers=h).status_code == 400
    # delete
    assert c.delete(f"{B}/{gid}", headers=h).status_code == 200 and state["removed"] == ["501"]
    assert c.get(f"{B}/{gid}", headers=h).status_code == 404
