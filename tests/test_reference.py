import httpx
from fastapi.testclient import TestClient

from app.main import create_app
from tests.test_monitor import headers, install

B = "/safe-fare/api/v1/reference"


def vendor(req: httpx.Request):
    p = req.url.path
    if p.endswith("getTerminalType"):
        data = [{"name": "T1", "protocols": [{"key": "JT808", "value": "JT/T 808"}]}]
    elif p.endswith("getDeviceType"):
        data = [{"id": 10 * int(req.url.params["type"]), "en": f"Type{req.url.params['type']}"}]
    elif p.endswith("getAlarmType"):
        data = [{"id": 7, "value": "OVERSPEED", "label": "Overspeed", "type": 2}]
    else:
        data = None
    return httpx.Response(200, json={"code": 200, "msg": "ok", "data": data})


def test_reference_vendor_persist_and_status_catalog(seeded):
    install(vendor)
    c = TestClient(create_app(start_pollers=False))
    h = headers(c)
    m = c.get(f"{B}/device-models", headers=h).json()
    assert m["extend"]["source"] == "VENDOR" and m["data"][0]["protocols"][0]["code"] == "JT808"
    assert [p["code"] for p in c.get(f"{B}/protocols", headers=h).json()["data"]] == ["JT808"]
    o = c.get(f"{B}/object-types", headers=h).json()
    assert [x["category"] for x in o["data"]] == [1, 2, 3, 4]
    a = c.get(f"{B}/alarm-types?category=2", headers=h).json()
    assert a["data"][0]["code"] == "OVERSPEED" and a["data"][0]["defaultSeverity"] == 3
    st = c.get(f"{B}/statuses", headers=h).json()["data"]
    assert len(st["statusSets"]) == 16 and "paging" in st["conventions"]
