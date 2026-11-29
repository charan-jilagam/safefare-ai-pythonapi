import datetime as dt
import json

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.common import times
from app.main import create_app
from tests.test_monitor import headers, install

B = "/safe-fare/api/v1/alarms"


def _vendor_now():
    z = dt.timezone(dt.timedelta(hours=5, minutes=30))
    return dt.datetime.now(z).strftime("%Y-%m-%d %H:%M:%S")


def test_ai_alarms_vendor_store_notify_idempotent_and_fallback(with_devices):
    with with_devices.begin() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('alarm.read','','TENANT')"))
        c.execute(text("INSERT INTO dbo.alarm_types (id, code, label, category, default_severity, is_active) VALUES "
                       "(7,'DROWSY','Drowsy',1,2,1), (30,'OVERSPEED','Overspeed',3,3,1)"))
    now = _vendor_now()
    state = {"down": False, "bodies": []}

    def vendor(req: httpx.Request):
        if state["down"]:
            return httpx.Response(200, json={"code": 503, "msg": "Rate limit exceeded. Please retry in 5 seconds."})
        state["bodies"].append(json.loads(req.content))
        item = {"alarmId": "A1", "deviceId": "863000000001", "deviceName": "bus-1", "alarmType": 7, "alarmName": "Drowsy",
                "alarmTime": now, "aviPath": "/m/a.mp4", "imagePath": "/m/a.jpg", "duration": "12s", "speed": "40.5",
                "lon": "77.59", "lat": "12.97"}
        return httpx.Response(200, json={"code": 200, "msg": "ok", "data": [item], "total": 1})
    install(vendor)
    c = TestClient(create_app(start_pollers=False))
    h = headers(c)
    q = "?from=2026-01-01T00:00:00Z&to=2026-01-05T00:00:00Z"
    r = c.get(f"{B}/ai{q}", headers=h).json()
    assert r["extend"]["source"] == "VENDOR" and r["data"][0]["alarmName"] == "Drowsy"
    assert r["data"][0]["severity"] == 2 and r["data"][0]["durationSeconds"] == 12 and r["data"][0]["id"]
    assert state["bodies"][0]["queryParams"] == ["863000000001"] and state["bodies"][0]["ids"] == [7]
    assert r["data"][0]["videoUrl"].endswith("/m/a.mp4")
    c.get(f"{B}/ai{q}", headers=h)                                     # same alarm again: no duplicate
    with with_devices.begin() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM dbo.alarms")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM dbo.alarm_media")).scalar() == 2
        assert conn.execute(text("SELECT COUNT(*) FROM dbo.notifications WHERE type='AI_EVENT'")).scalar() == 1
    state["down"] = True                                               # vendor limited -> stored alarms
    frm = (times.now() - dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    to = (times.now() + dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    r2 = c.get(f"{B}/ai?from={frm}&to={to}", headers=h).json()
    assert r2["extend"]["source"] == "LOCAL" and r2["data"][0]["deviceName"] == "bus-1"
    assert r2["data"][0]["videoUrl"].endswith("/m/a.mp4") and r2["data"][0]["alarmName"] == "Drowsy"
    assert c.get(f"{B}/ai?from=2026-01-05T00:00:00Z&to=2026-01-01T00:00:00Z", headers=h).status_code == 400
    assert c.get(f"{B}/ai?from=2026-01-01T00:00:00Z&to=2026-03-01T00:00:00Z", headers=h).status_code == 400


def test_alarm_poller_pages_and_window(with_devices):
    import datetime as dt2
    from app.polling import scheduler
    with with_devices.begin() as c:
        c.execute(text("INSERT INTO dbo.alarm_types (id, code, label, category, default_severity, is_active) VALUES "
                       "(7,'DROWSY','Drowsy',1,2,1)"))
    now = _vendor_now()
    pages = []

    def vendor(req: httpx.Request):
        b = json.loads(req.content)
        pages.append(b["pageNumber"])
        n = b["pageNumber"]
        item = {"alarmId": f"P{n}", "deviceId": "863000000001", "deviceName": "bus-1", "alarmType": 7,
                "alarmName": "Drowsy", "alarmTime": now}
        return httpx.Response(200, json={"code": 200, "msg": "ok", "data": [item], "total": 150})
    install(vendor)
    to = times.now()
    assert scheduler.poll_alarm_pages(1, "AI", to - dt2.timedelta(hours=1), to, [1]) is True
    assert pages == [1, 2]                                        # 150 total at 100/page = two pages
    with with_devices.begin() as c:
        assert c.execute(text("SELECT COUNT(*) FROM dbo.alarms")).scalar() == 2
    lb, cu = dt2.timedelta(minutes=30), dt2.timedelta(hours=12)
    assert scheduler.alarm_window_start(None, to, lb, cu) == to - cu                 # first run: catch-up floor
    assert scheduler.alarm_window_start(to - dt2.timedelta(minutes=1), to, lb, cu) == to - dt2.timedelta(minutes=31)
    assert scheduler.alarm_window_start(to - dt2.timedelta(days=3), to, lb, cu) == to - cu
