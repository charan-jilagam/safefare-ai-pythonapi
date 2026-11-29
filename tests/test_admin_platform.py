from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db
from app.common import times
from app.main import create_app
from app.security import tokens
from tests.test_monitor import headers

B = "/safe-fare/api/v1"


def _platform_headers(perms):
    with db.transaction() as c:
        c.execute(text("INSERT INTO dbo.users (tenant_id, email, display_name, password_hash, role_id) "
                       "VALUES (NULL, 'root@sf.test', 'Root', 'x', 1)"))
        uid = c.execute(text("SELECT id FROM dbo.users WHERE email = 'root@sf.test'")).scalar()
    tok = tokens.issue_access_token(uid, None, "ADMIN", perms, times.now())
    return {"Authorization": f"Bearer {tok}"}


def test_menus_admin_and_audit(seeded):
    with db.transaction() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('menu.manage','','PLATFORM'), ('audit.read','','TENANT'), ('tenant.all','','PLATFORM')"))
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    assert cl.get(f"{B}/menus", headers=h).status_code == 403           # tenant admin lacks menu.manage
    ph = _platform_headers(["menu.manage", "tenant.all", "audit.read"])
    tree = cl.get(f"{B}/menus", headers=ph).json()["data"]
    assert [m["menuKey"] for m in tree] == ["devices", "admin"]
    new = {"menuKey": "fleet.x", "title": "X", "routePath": "/x", "parentId": 1}
    r = cl.post(f"{B}/menus", json=new, headers=ph)
    assert r.status_code == 201, r.text
    mid = r.json()["data"]["id"]
    assert cl.put(f"{B}/menus/1", json={**new, "menuKey": "devices", "parentId": mid}, headers=ph).status_code == 400  # cycle
    assert cl.put(f"{B}/menus/{mid}", json={**new, "requiredPermissionCode": "zzz"}, headers=ph).status_code == 400
    assert cl.delete(f"{B}/menus/1", headers=ph).status_code == 409      # has child
    assert cl.delete(f"{B}/menus/{mid}", headers=ph).status_code == 200
    # audit rows were written; tenant admin reads its own tenant's
    with db.transaction() as c:
        from app.common import audit
        audit.record(c, 1, 1, "USER_CREATE", "USER", 5, None, {"a": 1})
    h2 = headers(cl)
    a = cl.get(f"{B}/audit-logs?action=USER_", headers=h2).json()
    assert a["total"] == 1 and a["data"][0]["after"] == {"a": 1} and a["data"][0]["actorName"] == "Admin"
    assert cl.get(f"{B}/audit-logs?action=MENU_", headers=h2).json()["total"] == 0   # platform rows have no tenant


def test_platform_tenants(seeded):
    with db.transaction() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('tenant.all','','PLATFORM')"))
    cl = TestClient(create_app(start_pollers=False))
    ph = _platform_headers(["tenant.all"])
    assert cl.get(f"{B}/platform/tenants", headers=headers(cl)).status_code == 403
    r = cl.post(f"{B}/platform/tenants", json={"code": "beta-1", "name": "Beta", "timezone": "Asia/Kolkata"}, headers=ph)
    assert r.status_code == 201, r.text
    d = r.json()["data"]
    assert d["code"] == "BETA-1" and d["s3Prefix"] == "safefare/beta-1/" and d["timezone"] == "Asia/Kolkata"
    assert cl.post(f"{B}/platform/tenants", json={"code": "BETA-1", "name": "B"}, headers=ph).status_code == 409
    assert cl.post(f"{B}/platform/tenants", json={"code": "gam", "name": "G", "timezone": "Mars/Base"},
                   headers=ph).status_code == 400
    tid = d["id"]
    u = cl.put(f"{B}/platform/tenants/{tid}", json={"name": "Beta2", "status": "SUSPENDED"}, headers=ph).json()["data"]
    assert u["status"] == "SUSPENDED" and u["timezone"] == "UTC"
    assert cl.post(f"{B}/platform/switch-tenant", json={"tenantId": tid}, headers=ph).status_code == 400   # not ACTIVE
    sw = cl.post(f"{B}/platform/switch-tenant", json={"tenantId": 1}, headers=ph).json()["data"]
    assert sw["header"] == "X-Tenant-Id" and sw["code"] == "ACME"
    assert cl.get(f"{B}/platform/tenants?status=SUSPENDED", headers=ph).json()["data"][0]["id"] == tid
    assert cl.delete(f"{B}/platform/tenants/{tid}", headers=ph).status_code == 200
    assert cl.get(f"{B}/platform/tenants/{tid}", headers=ph).json()["data"]["status"] == "CLOSED"
    assert cl.get(f"{B}/platform/tenants/999", headers=ph).status_code == 404
