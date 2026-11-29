from fastapi.testclient import TestClient

from app.main import create_app

PW = "Passw0rd!!x"


def client():
    return TestClient(create_app(start_pollers=False), raise_server_exceptions=False)


def login(c, password=PW):
    return c.post("/safe-fare/api/v1/auth/login",
                  json={"tenantCode": "ACME", "login": "admin@acme.test", "password": password})


def test_login_returns_tokens_and_screens(seeded):
    r = login(client())
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["tokenType"] == "Bearer" and d["user"]["tenantCode"] == "ACME"
    assert "device.read" in d["user"]["permissions"] and "driver.app" not in d["user"]["permissions"]
    assert [s["menuKey"] for s in d["screens"]] == ["devices"]      # 'admin' needs a platform permission


def test_wrong_password_is_generic_and_locks_after_five(seeded):
    c = client()
    for _ in range(5):
        r = login(c, "nope")
        assert r.status_code == 401 and r.json()["extend"]["errorCode"] == "INVALID_CREDENTIALS"
    assert login(c).status_code == 401           # locked even with the right password


def test_me_requires_token_and_works_with_it(seeded):
    c = client()
    assert c.get("/safe-fare/api/v1/me").status_code == 401
    tok = login(c).json()["data"]["accessToken"]
    r = c.get("/safe-fare/api/v1/me", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200 and r.json()["data"]["email"] == "admin@acme.test"


def test_refresh_rotates_and_reuse_revokes_everything(seeded):
    c = client()
    first = login(c).json()["data"]["refreshToken"]
    r2 = c.post("/safe-fare/api/v1/auth/refresh", json={"refreshToken": first})
    assert r2.status_code == 200
    second = r2.json()["data"]["refreshToken"]
    assert c.post("/safe-fare/api/v1/auth/refresh", json={"refreshToken": first}).status_code == 401   # reuse
    assert c.post("/safe-fare/api/v1/auth/refresh", json={"refreshToken": second}).status_code == 401  # all revoked


def test_tenant_header_other_tenant_is_denied(seeded):
    c = client()
    tok = login(c).json()["data"]["accessToken"]
    r = c.get("/safe-fare/api/v1/me", headers={"Authorization": f"Bearer {tok}", "X-Tenant-Id": "999"})
    assert r.status_code == 403 and r.json()["extend"]["errorCode"] == "TENANT_ACCESS_DENIED"


def test_change_password_policy_and_revocation(seeded):
    c = client()
    d = login(c).json()["data"]
    h = {"Authorization": f"Bearer {d['accessToken']}"}
    assert c.post("/safe-fare/api/v1/me/password", headers=h,
                  json={"currentPassword": "bad", "newPassword": "Newpassw0rd1"}).status_code == 400
    assert c.post("/safe-fare/api/v1/me/password", headers=h,
                  json={"currentPassword": PW, "newPassword": "short"}).json()["extend"]["errorCode"] == "PASSWORD_POLICY"
    assert c.post("/safe-fare/api/v1/me/password", headers=h,
                  json={"currentPassword": PW, "newPassword": "Newpassw0rd1"}).status_code == 200
    assert c.post("/safe-fare/api/v1/auth/refresh", json={"refreshToken": d["refreshToken"]}).status_code == 401
    assert login(c, "Newpassw0rd1").status_code == 200


def test_preferences_roundtrip(seeded):
    c = client()
    h = {"Authorization": f"Bearer {login(c).json()['data']['accessToken']}"}
    assert c.get("/safe-fare/api/v1/me/preferences", headers=h).json()["data"]["theme"] == "sky_blue"
    body = {"theme": "dark_1", "homeModules": ["map"], "deviceInfoFields": [], "videoLayout": "GRID_9",
            "trackAlarmTypeIds": [], "alarmPopupCloseSec": 20, "alarmPopupMax": 5, "expiryReminderDays": 7,
            "expiryReminderMode": "BADGE"}
    r = c.put("/safe-fare/api/v1/me/preferences", headers=h, json=body)
    assert r.status_code == 200 and r.json()["data"]["theme"] == "dark_1"
    assert c.get("/safe-fare/api/v1/me/preferences", headers=h).json()["data"]["videoLayout"] == "GRID_9"
