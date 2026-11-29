import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db
from app.main import create_app
from tests.test_monitor import headers, install

B = "/safe-fare/api/v1/voices"


def ok(data):
    return httpx.Response(200, json={"code": 200, "msg": "ok", "data": data})


def test_voices(seeded):
    with db.transaction() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('voice.read','','TENANT'), ('voice.create','','TENANT'), "
                       "('geofence.read','','TENANT')"))
    st = {"voices": [{"id": 7, "name": "Stop", "fileSize": 1.256, "path": "/a/stop.wav", "ftpPath": "https://ftp/",
                      "userId": 9, "importType": 1, "createTime": "2026-11-01 10:00:00"}], "added": None}

    def vendor(req: httpx.Request):
        p = req.url.path
        if p.endswith("/user/current") or p.endswith("/user/getCurrentUser") or "current" in p:
            return ok({"userId": 9, "userName": "k", "parentId": 0})
        if p.endswith("/voice/getVoice"):
            return ok(st["voices"])
        if p.endswith("/voice/addVoice"):
            st["added"] = req.headers["content-type"]
            st["voices"].append({"id": 8, "name": "Next", "fileSize": 2, "path": "/a/next.wav", "userId": 9})
            return ok(None)
        if p.endswith("/path/getVoice"):
            return ok([{"id": 7, "name": "Stop", "path": "/a/stop.wav"}])
        return ok(None)
    install(vendor)
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    r = cl.get(B, headers=h).json()
    assert r["data"][0]["name"] == "Stop" and r["data"][0]["fileSizeMb"] == 1.26 and r["data"][0]["url"] == "https://ftp/a/stop.wav"
    assert cl.post(B, data={"name": "x"}, files={"file": ("a.mp3", b"abc")}, headers=h).status_code == 400
    up = cl.post(B, data={"name": "Next"}, files={"file": ("n.wav", b"RIFFxxxx", "audio/wav")}, headers=h)
    assert up.status_code == 201, up.text
    assert "multipart/form-data" in st["added"] and [v["name"] for v in up.json()["data"]] == ["Next", "Stop"]
    assert cl.get(f"{B}/fence", headers=h).json()["data"][0]["vendorVoiceId"] == 7
