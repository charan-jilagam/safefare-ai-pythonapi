import httpx
from fastapi.testclient import TestClient

from app.main import create_app
from tests.test_monitor import headers, install

U = "/safe-fare/api/v1/devices/1/track?from=2026-10-31T00:00:00Z&to=2026-10-31T23:00:00Z"


def test_track_vendor_persist_then_local(with_devices):
    state = {"down": False}

    def vendor(req: httpx.Request):
        if state["down"]:
            return httpx.Response(200, json={"code": 503, "msg": "Rate limit exceeded. Please retry in 5 seconds."})
        assert req.url.params["queryParam"] == "863000000001" and req.url.params["posStatus"] == "0"
        pts = [{"devTime": "2026-10-31 12:00:00", "lat": 12.97, "lon": 77.59, "speed": 40, "direct": 90, "mileage": 1.2345,
                "positionState": 1, "power": "80", "stopTime": 0, "typeAlarm": ""},
               {"devTime": "2026-10-31 12:00:10", "lat": 12.98, "lon": 77.60, "speed": 42, "positionState": 1}]
        return httpx.Response(200, json={"code": 200, "msg": "ok", "data": {
            "trackList": pts, "relativeMileage": 3.5, "firstTime": "2026-10-31 12:00:00", "lastTime": "2026-10-31 12:00:10"}})
    install(vendor)
    c = TestClient(create_app(start_pollers=False))
    h = headers(c)
    r = c.get(U, headers=h).json()
    assert r["extend"]["source"] == "VENDOR" and r["data"]["pointCount"] == 2 and r["data"]["relativeMileageKm"] == 3.5
    p0 = r["data"]["points"][0]
    assert p0["deviceTime"] == "2026-10-31T12:00:00+05:30" and p0["mileageKm"] == 1.235 and p0["batteryPct"] == 80
    state["down"] = True
    r2 = c.get(U, headers=h).json()
    assert r2["extend"]["source"] == "LOCAL" and r2["data"]["pointCount"] == 2
    # vendor down and nothing stored for UNLOCATED -> DATA_UNAVAILABLE (same as the Java service)
    assert c.get(U + "&positionFilter=UNLOCATED", headers=h).json()["extend"]["errorCode"] == "DATA_UNAVAILABLE"
    assert c.get(U.replace("2026-10-31T23", "2026-12-31T23"), headers=h).status_code == 400
    assert c.get(U + "&positionFilter=X", headers=h).status_code == 400
    assert c.get(U.replace("/1/", "/99/"), headers=h).status_code == 404
