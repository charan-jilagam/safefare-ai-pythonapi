from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db
from app.main import create_app
from tests.test_monitor import headers

B = "/safe-fare/api/v1"


def test_roles_permissions_and_grid(seeded):
    with db.transaction() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('role.read','','TENANT'), ('role.permission.read','','TENANT'), "
                       "('role.permission.update','','TENANT'), ('role.permission.create','','TENANT'), "
                       "('role.permission.delete','','TENANT'), ('role.manage','','PLATFORM'), ('x.plat','','PLATFORM')"))
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    roles = cl.get(f"{B}/roles", headers=h).json()["data"]
    viewer = next(r for r in roles if r["code"] == "VIEWER")
    assert next(r for r in roles if r["code"] == "ADMIN")["fullAccess"] is True
    vid = viewer["id"]
    assert cl.post(f"{B}/roles", json={"code": "X1", "description": "d"}, headers=h).status_code == 403
    # add / replace / remove
    r = cl.post(f"{B}/roles/{vid}/permissions", json={"permissionCodes": ["device.read", "device.write"]}, headers=h)
    assert r.json()["data"]["permissionCodes"] == ["device.read", "device.write"]
    assert cl.post(f"{B}/roles/{vid}/permissions", json={"permissionCodes": ["nope"]}, headers=h).status_code == 400
    assert cl.post(f"{B}/roles/{vid}/permissions", json={"permissionCodes": ["x.plat"]}, headers=h).status_code == 409
    r = cl.put(f"{B}/roles/{vid}/permissions", json={"permissionCodes": ["device.read"]}, headers=h)
    assert r.json()["data"]["permissionCodes"] == ["device.read"]
    r = cl.delete(f"{B}/roles/{vid}/permissions?codes=device.read", headers=h)
    assert r.json()["data"]["permissionCodes"] == []
    admin = next(r for r in roles if r["code"] == "ADMIN")["id"]
    assert cl.put(f"{B}/roles/{admin}/permissions", json={"permissionCodes": []}, headers=h).status_code == 409
    m = cl.get(f"{B}/roles/permission-matrix", headers=h).json()["data"]
    assert m["tenantId"] == 1 and {x["code"] for x in m["permissions"]} >= {"device.read"}
    # menu grid
    g = cl.get(f"{B}/roles/{vid}/menu-permissions", headers=h).json()["data"]
    assert g["roleCode"] == "VIEWER" and g["menus"]
    assert cl.put(f"{B}/roles/{vid}/menu-permissions", json={"permissionCodes": ["not.on.grid"]}, headers=h).status_code == 400
    code = g["menus"][0]["access"]["permissionCode"]
    g2 = cl.put(f"{B}/roles/{vid}/menu-permissions", json={"permissionCodes": [code]}, headers=h).json()["data"]
    assert g2["menus"][0]["access"]["granted"] is True
    # catalog
    cat = cl.get(f"{B}/permissions", headers=h).json()["data"]
    assert all(p["scope"] == "TENANT" for p in cat)
