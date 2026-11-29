import json

import httpx
from fastapi.testclient import TestClient

from app.main import create_app
from app.vendor import client as vc
from app.vendor.client import VendorClient
from app.vendor.credentials import VendorCredentials
from tests.test_auth import login

VEHICLE = {"vehicleId": 43, "plate": "bus-1", "terminalNo": "863000000001", "devTime": "2026-10-31 12:00:00",
           "lat": 12.97, "lon": 77.59, "speed": 41, "direct": 90, "high": 900, "mileage": 123.4567, "vehicleState": 1,
           "posState": 1, "power": "88", "gsmSin": 4, "netModel": 3, "alarm": "overspeed", "videoType": 1,
           "accState": 1}


def install(handler):
    vc.set_client(VendorClient(transport=httpx.MockTransport(handler),
                               resolver=lambda t: VendorCredentials("https://vendor.test/api/", None, "K")))


def headers(c):
    return {"Authorization": f"Bearer {login(c).json()['data']['accessToken']}"}


def test_realtime_vendor_then_local_fallback(with_devices):
    calls = {"n": 0}

    def handler(req: httpx.Request):
        calls["n"] += 1
        if calls["n"] == 1:
            body = json.loads(req.content)
            assert body == {"queryType": "1", "queryParams": ["863000000001"]}     # unlinked device is never sent
            return httpx.Response(200, json={"code": 200, "msg": "ok", "data": {"onlineNum": 1, "offlineNum": 0,
                                                                                  "list": [VEHICLE]}})
        return httpx.Response(200, json={"code": 503, "msg": "Rate limit exceeded. Please retry in 5 seconds."})
    install(handler)
    c = TestClient(create_app(start_pollers=False))
    h = headers(c)

    r = c.get("/safe-fare/api/v1/monitor/realtime", headers=h).json()
    assert r["extend"]["source"] == "VENDOR" and r["extend"]["persisted"] is True
    d = r["data"]["devices"][0]
    assert (d["name"], d["statusCode"], d["speedKmh"], d["batteryPct"], d["mileageKm"]) == ("bus-1", 1, 41, 88, 123.457)
    assert r["data"]["onlineCount"] == 1
    assert d["deviceTime"] == "2026-10-31T12:00:00+05:30"          # stored UTC, answered in the API zone

    r2 = c.get("/safe-fare/api/v1/monitor/realtime", headers=h).json()   # vendor rate-limited -> stored data
    assert r2["extend"]["source"] == "LOCAL" and r2["extend"]["fallbackReason"] == "VENDOR_RATE_LIMITED"
    assert r2["extend"]["stale"] is True and r2["data"]["devices"][0]["name"] == "bus-1"
    assert "Vendor unavailable" in r2["msg"]


def test_realtime_needs_permission_and_known_devices(with_devices):
    install(lambda req: httpx.Response(200, json={"code": 200, "data": None}))
    c = TestClient(create_app(start_pollers=False))
    assert c.get("/safe-fare/api/v1/monitor/realtime").status_code == 401
    r = c.get("/safe-fare/api/v1/monitor/realtime?deviceIds=999", headers=headers(c))
    assert r.status_code == 404


def test_unlinked_only_tenant_answers_empty_without_calling_vendor(seeded):
    from sqlalchemy import text
    with seeded.begin() as c:
        c.execute(text("INSERT INTO dbo.devices (tenant_id, name, terminal_no) VALUES (1, 'x', NULL)"))
    called = []
    install(lambda req: called.append(1) or httpx.Response(200, json={"code": 200, "data": None}))
    c = TestClient(create_app(start_pollers=False))
    r = c.get("/safe-fare/api/v1/monitor/realtime", headers=headers(c)).json()
    assert r["data"] == {"onlineCount": 0, "offlineCount": 0, "devices": []} and not called
    assert r["extend"]["fallbackReason"] == "NOT_LINKED_TO_VENDOR"
