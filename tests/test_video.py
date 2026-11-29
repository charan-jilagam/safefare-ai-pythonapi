import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db
from app.main import create_app
from tests.test_monitor import headers, install

B = "/safe-fare/api/v1"


def ok(data):
    return httpx.Response(200, json={"code": 200, "msg": "ok", "data": data})


def test_video(with_devices, monkeypatch):
    with db.transaction() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('video.playback','','TENANT'), ('video.live','','TENANT')"))
    st = {"up": 2, "down": False}

    def vendor(req: httpx.Request):
        if st["down"]:
            return httpx.Response(200, json={"code": 503, "msg": "Rate limit exceeded. Please retry in 5 seconds."})
        p = req.url.path
        if p.endswith("/video/devRecordQuery"):
            return ok({"listFile": [{"channel": 1, "begintime": "20261101080000", "endtime": "20261101081000",
                                     "datatype": 0, "codetype": 1, "fireSize": 12.5},
                                    {"channel": None, "begintime": "x"}]})
        if p.endswith("/video/monthlyCalendar"):
            return ok("1,5,5,40,x")
        if p.endswith("/video/devFtpUpload"):
            return ok({"uuid": "U-1"})
        if p.endswith("/cmd/getUploadResult"):
            return ok({"status": st["up"], "url": "https://f/x.mp4" if st["up"] == 0 else None})
        if p.endswith("/video/getAvSdkTempTk"):
            return ok({"tempTk": "TK", "createTime": "2026-11-01 10:00:00"})
        return ok(None)
    install(vendor)
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    q = "from=2026-11-01T00:00:00Z&to=2026-11-02T00:00:00Z"
    r = cl.get(f"{B}/devices/1/recordings?{q}", headers=h).json()
    assert r["extend"]["source"] == "VENDOR" and len(r["data"]) == 1 and r["data"][0]["fileSizeMb"] == 12.5
    assert cl.get(f"{B}/devices/1/recordings?from=2026-11-02T00:00:00Z&to=2026-11-01T00:00:00Z", headers=h).status_code == 400
    assert cl.get(f"{B}/devices/1/recording-calendar?month=2026-11", headers=h).json()["data"] == [1, 5]
    st["down"] = True                                           # vendor down: stored rows are served
    loc = cl.get(f"{B}/devices/1/recordings?{q}", headers=h).json()
    assert loc["extend"]["source"] == "LOCAL" and len(loc["data"]) == 1
    assert cl.get(f"{B}/devices/1/recording-calendar?month=2026-11", headers=h).json()["data"] == [1]
    st["down"] = False
    # export lifecycle
    body = {"deviceId": 1, "channel": 1, "from": "2026-11-01T08:00:00Z", "to": "2026-11-01T08:10:00Z"}
    assert cl.post(f"{B}/video/exports", json={**body, "deviceId": 2}, headers=h).status_code == 409
    e = cl.post(f"{B}/video/exports", json=body, headers=h)
    assert e.status_code == 201, e.text
    jid = e.json()["data"]["id"]
    assert e.json()["data"]["status"] == "UPLOADING"
    assert cl.get(f"{B}/video/exports/{jid}", headers=h).json()["data"]["status"] == "UPLOADING"
    st["up"] = 0
    from app.polling.scheduler import poll_exports
    import app.polling.scheduler as sch
    monkeypatch.setattr(sch, "tenants_with_vendor", lambda: [1])
    poll_exports()
    done = cl.get(f"{B}/video/exports/{jid}", headers=h).json()["data"]
    assert done["status"] == "READY" and done["url"] == "https://f/x.mp4" and done["readyAt"]
    assert cl.get(f"{B}/video/exports", headers=h).json()["total"] == 1
    tk = cl.get(f"{B}/video/sdk-token", headers=h).json()["data"]
    assert tk["token"] == "TK" and tk["expiresAt"] > tk["createdAt"]
