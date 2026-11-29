import json

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db
from app.main import create_app
from tests.test_monitor import headers, install

B = "/safe-fare/api/v1"


def ok(data):
    return httpx.Response(200, json={"code": 200, "msg": "ok", "data": data})


def test_commands_flow(with_devices):
    with db.transaction() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('command.send','','TENANT'), ('command.critical','','TENANT')"))
    seen = {}

    def vendor(req: httpx.Request):
        p = req.url.path
        if p.endswith("/command/textDownload"):
            seen["text"] = dict(req.url.params)
            return ok({"successList": [{"terminalNo": "863000000001", "commandNo": "C1"}], "failList": []})
        if p.endswith("/command/propertiesQuery"):
            return ok({"commandNo": "P1"})
        if p.endswith("/command/getResult"):
            no = req.url.params["commandNo"]
            if no == "P1":
                return ok({"commandNo": "P1", "result": "SUCCESS", "cmdType": 5,
                           "resultResponse": {"iccid": "8991", "firmwareVersion": "v9"}})
            return ok({"commandNo": no, "result": "SUCCESS", "cmdType": 1})
        if p.endswith("/command/queryPassThroughData"):
            return ok([{"id": "m1", "messageType": "7", "content": "AB", "createTime": "2026-11-01 10:00:00",
                        "updateTime": "2026-11-01 10:00:00"}])
        return ok(None)
    install(vendor)
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    assert len(cl.get(f"{B}/commands/types", headers=h).json()["data"]) == 27
    send = {"type": "TEXT_MESSAGE", "deviceIds": [1], "params": {"text": "hello"}}
    assert cl.post(f"{B}/commands", json={**send, "params": {"text": ""}}, headers=h).status_code == 400
    assert cl.post(f"{B}/commands", json={**send, "params": {"text": "x", "bad": 1}}, headers=h).status_code == 400
    assert cl.post(f"{B}/commands", json={**send, "deviceIds": [2]}, headers=h).status_code == 409   # unlinked
    assert cl.post(f"{B}/commands", json={"type": "OVERSPEED", "deviceIds": [1], "params": {"text": "abc"}}, headers=h).status_code == 400
    assert cl.post(f"{B}/commands", json={"type": "MILEAGE_RESET", "deviceIds": [1], "params": {"text": "100"}},
                   headers=h).status_code == 409                                              # needs confirm
    r = cl.post(f"{B}/commands", json=send, headers=h)
    assert r.status_code == 201, r.text
    d = r.json()["data"]
    assert d["status"] == "SENT" and d["targets"][0]["vendorCommandNo"] == "C1" and seen["text"]["terminalNo"] == "863000000001"
    g = cl.get(f"{B}/commands/{d['id']}", headers=h).json()
    assert g["data"]["status"] == "SUCCESS" and g["data"]["targets"][0]["vendorResult"] == "SUCCESS"
    assert g["extend"]["source"] == "VENDOR"
    # properties query stores terminal attributes
    p = cl.post(f"{B}/commands", json={"type": "PROPERTIES_QUERY", "deviceIds": [1]}, headers=h).json()["data"]
    cl.get(f"{B}/commands/{p['id']}", headers=h)
    with db.read_only() as c:
        row = db.one(c, "SELECT iccid, firmware_version FROM dbo.devices WHERE id = 1")
    assert row == {"iccid": "8991", "firmware_version": "v9"}
    assert cl.get(f"{B}/commands?type=TEXT_MESSAGE", headers=h).json()["total"] == 1
    # pass-through
    pt = cl.get(f"{B}/devices/1/passthrough-data?type=7&from=2026-11-01T00:00:00Z&to=2026-11-02T00:00:00Z", headers=h).json()
    assert pt["data"][0]["content"] == "AB" and pt["data"][0]["messageType"] == 7
    pt2 = cl.get(f"{B}/devices/1/passthrough-data?type=7&from=2026-11-01T00:00:00Z&to=2026-11-02T00:00:00Z", headers=h).json()
    assert len(pt2["data"]) == 1                                                              # upsert, not duplicate
