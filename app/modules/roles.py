"""Global roles, the permission catalog, tenant role permissions and the role-permission menu grid."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, field_validator

from .. import db
from ..common import audit, envelope
from ..common.errors import ApiException, ErrorCode
from ..common.util import in_clause
from ..security.deps import require
from ..security.permissions import resolver
from ..security.principal import AuthPrincipal

router = APIRouter(prefix="/api/v1", tags=["roles"])
PROTECTED = {"ADMIN", "MANAGER", "OPERATOR", "DRIVER", "DISPATCHER", "VIEWER"}
COLUMN = {"READ": "view", "CREATE": "add", "UPDATE": "edit", "DELETE": "delete"}


# ---- helpers ---------------------------------------------------------------------------------------------
def _perm_dto(p: dict) -> dict:
    return {"code": p["code"], "description": p["description"], "scope": p["scope"]}


def _load_role(conn, rid: int) -> dict:
    r = db.one(conn, "SELECT role_id, code, description FROM dbo.roles WHERE role_id = :i", i=rid)
    if not r:
        raise ApiException.not_found("Role")
    return r


def _all_roles(conn) -> list[dict]:
    return db.rows(conn, "SELECT role_id, code, description FROM dbo.roles ORDER BY code")


def _require_platform(me: AuthPrincipal):
    if not me.is_platform:
        raise ApiException.forbidden("Only the Safe-Fare Admin can change global definitions")


def _role_perms(me: AuthPrincipal, r: dict, tenant_id: int) -> dict:
    codes = sorted(resolver.tenant_role_permissions(tenant_id, r["role_id"], r["code"]))
    admin = r["code"] == "ADMIN"
    return {"roleId": r["role_id"], "roleCode": r["code"], "tenantId": tenant_id, "fullAccess": admin,
            "editable": (not admin) and me.has("role.permission.update"), "permissionCodes": codes}


def _role_dto(conn, r: dict, me: AuthPrincipal) -> dict:
    t = me.tenant_id_or_none()
    base = {"id": r["role_id"], "code": r["code"], "description": r["description"],
            "protectedRole": r["code"] in PROTECTED, "fullAccess": r["code"] == "ADMIN"}
    if t is None:
        return {**base, "tenantId": None, "permissionCodes": [], "assignable": False, "activeUsers": None}
    codes = sorted(resolver.tenant_role_permissions(t, r["role_id"], r["code"]))
    users = int(db.scalar(conn, "SELECT COUNT(*) FROM dbo.users WHERE role_id = :r AND tenant_id = :t AND deleted_at IS NULL",
                          r=r["role_id"], t=t) or 0)
    return {**base, "tenantId": t, "permissionCodes": codes, "assignable": set(me.permissions) >= set(codes),
            "activeUsers": users}


def _editable(conn, rid: int) -> dict:
    r = _load_role(conn, rid)
    if r["code"] == "ADMIN":
        raise ApiException(ErrorCode.PROTECTED_ROLE,
                           "ADMIN has full access within its tenant by policy; its permissions cannot be edited")
    return r


def _valid_codes(conn, codes) -> set[str]:
    codes = set(codes)
    if not codes:
        return codes
    frag, params = in_clause("c", sorted(codes))
    found = {p["code"]: p for p in db.rows(conn, f"SELECT code, scope FROM dbo.permissions WHERE code IN ({frag})", **params)}
    unknown = sorted(codes - set(found))
    if unknown:
        raise ApiException(ErrorCode.INVALID_REFERENCE, f"Unknown permission code: {unknown}")
    platform = sorted(c for c, p in found.items() if p["scope"] == "PLATFORM")
    if platform:
        raise ApiException(ErrorCode.PLATFORM_PERMISSION,
                           f"Platform permissions cannot be assigned to tenant roles: {platform}")
    return codes


def _require_held(me: AuthPrincipal, codes):
    missing = sorted(c for c in codes if not me.has(c))
    if missing:
        raise ApiException.forbidden(f"You cannot grant or remove permissions you do not hold: {missing}")


def _stored(conn, tenant_id: int, rid: int) -> set[str]:
    return {r["permission_code"] for r in db.rows(
        conn, "SELECT permission_code FROM dbo.role_permissions WHERE tenant_id = :t AND role_id = :r", t=tenant_id, r=rid)}


def _write(conn, tenant_id: int, rid: int, before: set[str], after: set[str]):
    removed, added = before - after, after - before
    if removed:
        frag, params = in_clause("x", sorted(removed))
        db.execute(conn, "DELETE FROM dbo.role_permissions WHERE tenant_id = :t AND role_id = :r "
                         f"AND permission_code IN ({frag})", t=tenant_id, r=rid, **params)
    for code in sorted(added):
        db.execute(conn, "INSERT INTO dbo.role_permissions (tenant_id, role_id, permission_code) VALUES (:t, :r, :c)",
                   t=tenant_id, r=rid, c=code)
    resolver.invalidate_role(tenant_id, rid)


# ---- global roles ----------------------------------------------------------------------------------------
class CreateRole(BaseModel):
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]{1,29}$")
    description: str = Field(min_length=1, max_length=200)


class UpdateRole(BaseModel):
    description: str = Field(min_length=1, max_length=200)


class CodesBody(BaseModel):
    permissionCodes: list[str] = Field(max_length=300)

    @field_validator("permissionCodes")
    @classmethod
    def _nb(cls, v):
        if any(not c.strip() for c in v):
            raise ValueError("codes must not be blank")
        return v


@router.get("/roles")
def list_roles(me: AuthPrincipal = Depends(require("role.read"))):
    with db.read_only() as c:
        return envelope.listing([_role_dto(c, r, me) for r in _all_roles(c)])


@router.get("/roles/permission-matrix")
def matrix(me: AuthPrincipal = Depends(require("role.permission.read"))):
    t = me.require_tenant()
    with db.read_only() as c:
        catalog = db.rows(c, "SELECT code, description, scope FROM dbo.permissions WHERE scope = 'TENANT' ORDER BY code")
        return envelope.ok({"tenantId": t, "permissions": [_perm_dto(p) for p in catalog],
                            "roles": [_role_perms(me, r, t) for r in _all_roles(c)]})


@router.get("/roles/{rid}")
def get_role(rid: int, me: AuthPrincipal = Depends(require("role.read"))):
    with db.read_only() as c:
        return envelope.ok(_role_dto(c, _load_role(c, rid), me))


@router.post("/roles")
def create_role(body: CreateRole, me: AuthPrincipal = Depends(require("role.manage"))):
    _require_platform(me)
    with db.transaction() as c:
        if db.one(c, "SELECT role_id FROM dbo.roles WHERE code = :c", c=body.code):
            raise ApiException(ErrorCode.ROLE_CODE_TAKEN)
        rid = db.insert_returning_id(c, "roles", {"code": body.code, "description": body.description.strip()}, "role_id")
        audit.record(c, me.tenant_id_or_none(), me.user_id, "ROLE_CREATE", "ROLE", rid, None, {"code": body.code})
        return envelope.created(_role_dto(c, _load_role(c, rid), me))


@router.put("/roles/{rid}")
def update_role(rid: int, body: UpdateRole, me: AuthPrincipal = Depends(require("role.manage"))):
    _require_platform(me)
    with db.transaction() as c:
        r = _load_role(c, rid)
        db.execute(c, "UPDATE dbo.roles SET description = :d WHERE role_id = :i", d=body.description.strip(), i=rid)
        audit.record(c, me.tenant_id_or_none(), me.user_id, "ROLE_UPDATE", "ROLE", rid,
                     {"description": r["description"]}, {"description": body.description.strip()})
        return envelope.ok(_role_dto(c, _load_role(c, rid), me))


@router.delete("/roles/{rid}")
def delete_role(rid: int, me: AuthPrincipal = Depends(require("role.manage"))):
    _require_platform(me)
    with db.transaction() as c:
        r = _load_role(c, rid)
        if r["code"] in PROTECTED:
            raise ApiException(ErrorCode.PROTECTED_ROLE)
        if int(db.scalar(c, "SELECT COUNT(*) FROM dbo.users WHERE role_id = :r", r=rid) or 0) > 0:
            raise ApiException(ErrorCode.ROLE_IN_USE)
        db.execute(c, "DELETE FROM dbo.role_permissions WHERE role_id = :r", r=rid)
        db.execute(c, "DELETE FROM dbo.roles WHERE role_id = :r", r=rid)
        resolver.invalidate_all_roles()
        audit.record(c, me.tenant_id_or_none(), me.user_id, "ROLE_DELETE", "ROLE", rid, {"code": r["code"]}, None)
    return envelope.ok(None)


# ---- tenant role permissions -----------------------------------------------------------------------------
@router.get("/roles/{rid}/permissions")
def role_permissions(rid: int, me: AuthPrincipal = Depends(require("role.permission.read"))):
    t = me.require_tenant()
    with db.read_only() as c:
        return envelope.ok(_role_perms(me, _load_role(c, rid), t))


def _mutate(me, rid, compute, action, check):
    with db.transaction() as c:
        role = _editable(c, rid)
        t = me.require_tenant()
        before = _stored(c, t, rid)
        after = compute(c, before)
        check(before, after)
        _write(c, t, rid, before, after)
        audit.record(c, t, me.user_id, action, "ROLE", rid, sorted(before), sorted(after))
    resolver.invalidate_role(t, rid)       # after commit: the resolver reads through its own connection
    return envelope.ok(_role_perms(me, role, t))


def replace_codes(me: AuthPrincipal, rid: int, codes) -> dict:
    """Shared by PUT /permissions and the menu grid save."""
    return _mutate(me, rid, lambda c, before: set(_valid_codes(c, codes)), "ROLE_PERMISSIONS_REPLACE",
                   lambda before, after: _require_held(me, (before | after) - (before & after)))


@router.post("/roles/{rid}/permissions")
def add_permissions(rid: int, body: CodesBody, me: AuthPrincipal = Depends(require("role.permission.create"))):
    wanted = set(body.permissionCodes)

    def compute(c, before):
        valid = _valid_codes(c, wanted)
        _require_held(me, valid)
        return before | valid
    return _mutate(me, rid, compute, "ROLE_PERMISSIONS_ADD", lambda b, a: None)


@router.put("/roles/{rid}/permissions")
def replace_permissions(rid: int, body: CodesBody, me: AuthPrincipal = Depends(require("role.permission.update"))):
    return replace_codes(me, rid, body.permissionCodes)


@router.delete("/roles/{rid}/permissions")
def remove_permissions(rid: int, codes: list[str] = Query(..., max_length=300),
                       me: AuthPrincipal = Depends(require("role.permission.delete"))):
    drop = set(codes)

    def compute(c, before):
        _require_held(me, drop)
        return before - drop
    return _mutate(me, rid, compute, "ROLE_PERMISSIONS_REMOVE", lambda b, a: None)


# ---- menu grid -------------------------------------------------------------------------------------------
def _cell(code, granted, can_edit, me):
    return {"permissionCode": code, "granted": code in granted, "editable": can_edit and me.has(code)}


def _menus_and_ops(conn):
    menus = db.rows(conn, "SELECT id, parent_id, menu_key, title, icon, required_permission_code, sort_order, is_active "
                          "FROM dbo.menu_items ORDER BY sort_order, id")
    ops = db.rows(conn, "SELECT menu_id, operation, permission_code, label FROM dbo.menu_operations "
                        "ORDER BY menu_id, sort_order, id")
    tenant_codes = {r["code"] for r in db.rows(conn, "SELECT code FROM dbo.permissions WHERE scope = 'TENANT'")}
    return menus, ops, tenant_codes


def _grid_codes(menus, ops, tenant_codes) -> set[str]:
    active, codes = set(), set()
    for m in menus:
        a = m["required_permission_code"]
        if m["is_active"] and (a is None or a in tenant_codes):
            active.add(m["id"])
            if a:
                codes.add(a)
    for o in ops:
        if o["menu_id"] in active and o["permission_code"] in tenant_codes:
            codes.add(o["permission_code"])
    return codes


def _build_grid(conn, me, role: dict) -> dict:
    menus, ops, tenant_codes = _menus_and_ops(conn)
    granted, can_edit = set(role["permissionCodes"]), role["editable"]
    by_menu: dict[int, list] = {}
    for o in ops:
        by_menu.setdefault(o["menu_id"], []).append(o)
    shown, rows = set(), []
    for m in menus:
        a = m["required_permission_code"]
        if not m["is_active"] or (a is not None and a not in tenant_codes):
            continue
        access = None
        if a:
            access = _cell(a, granted, can_edit, me)
            shown.add(a)
        cells: dict[str, dict] = {}
        actions: dict[str, list] = {}
        for o in by_menu.get(m["id"], []):
            code = o["permission_code"]
            if code not in tenant_codes:
                continue
            shown.add(code)
            label = o["label"]
            row = cells.setdefault(label, {})
            actions.setdefault(label, [])
            col = COLUMN.get(o["operation"])
            if col and col not in row:
                row[col] = _cell(code, granted, can_edit, me)
            else:
                actions[label].append({"label": label if col is None else f"{label} ({o['operation']})",
                                       "permissionCode": code, "granted": code in granted,
                                       "editable": can_edit and me.has(code)})
        resources = [{"label": lb, "view": r.get("view"), "add": r.get("add"), "edit": r.get("edit"),
                      "delete": r.get("delete"), "actions": actions[lb]} for lb, r in cells.items()]
        rows.append({"menuId": m["id"], "menuKey": m["menu_key"], "title": m["title"], "icon": m["icon"],
                     "parentId": m["parent_id"], "sortOrder": m["sort_order"], "access": access, "resources": resources})
    return {"tenantId": role["tenantId"], "roleId": role["roleId"], "roleCode": role["roleCode"],
            "fullAccess": role["fullAccess"], "editable": can_edit, "menus": rows,
            "otherPermissionCodes": sorted(granted - shown)}


@router.get("/roles/{rid}/menu-permissions")
def menu_grid(rid: int, me: AuthPrincipal = Depends(require("role.permission.read"))):
    t = me.require_tenant()
    with db.read_only() as c:
        return envelope.ok(_build_grid(c, me, _role_perms(me, _load_role(c, rid), t)))


@router.put("/roles/{rid}/menu-permissions")
def save_menu_grid(rid: int, body: CodesBody, me: AuthPrincipal = Depends(require("role.permission.update"))):
    t = me.require_tenant()
    with db.read_only() as c:
        current = _role_perms(me, _load_role(c, rid), t)
        grid = _grid_codes(*_menus_and_ops(c))
    ticked = set(body.permissionCodes)
    outside = sorted(ticked - grid)
    if outside:
        raise ApiException(ErrorCode.INVALID_VALUE,
                           f"Not a checkbox of the menu grid: {outside} (use /roles/{{id}}/permissions for these)")
    after = (set(current["permissionCodes"]) - grid) | ticked
    replace_codes(me, rid, after)
    with db.read_only() as c:
        return envelope.ok(_build_grid(c, me, _role_perms(me, _load_role(c, rid), t)))


# ---- permission catalog ----------------------------------------------------------------------------------
class CreatePermission(BaseModel):
    code: str = Field(max_length=60, pattern=r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")
    description: str = Field(min_length=1, max_length=200)
    scope: str = Field(pattern=r"^(TENANT|PLATFORM)$")


class UpdatePermission(BaseModel):
    description: str = Field(min_length=1, max_length=200)
    scope: str = Field(pattern=r"^(TENANT|PLATFORM)$")


@router.get("/permissions")
def permissions(me: AuthPrincipal = Depends(require("role.permission.read", "permission.manage"))):
    where = "" if me.is_platform else " WHERE scope = 'TENANT'"
    with db.read_only() as c:
        return envelope.listing([_perm_dto(p) for p in db.rows(
            c, "SELECT code, description, scope FROM dbo.permissions" + where + " ORDER BY code")])


@router.post("/permissions")
def create_permission(body: CreatePermission, me: AuthPrincipal = Depends(require("permission.manage"))):
    _require_platform(me)
    with db.transaction() as c:
        if db.one(c, "SELECT code FROM dbo.permissions WHERE code = :c", c=body.code):
            raise ApiException(ErrorCode.PERMISSION_CODE_TAKEN)
        db.execute(c, "INSERT INTO dbo.permissions (code, description, scope) VALUES (:c, :d, :s)",
                   c=body.code, d=body.description.strip(), s=body.scope)
        resolver.invalidate_catalog()
        dto = {"code": body.code, "description": body.description.strip(), "scope": body.scope}
        audit.record(c, me.tenant_id_or_none(), me.user_id, "PERMISSION_CREATE", "PERMISSION", body.code, None, dto)
        return envelope.created(dto)


@router.put("/permissions/{code}")
def update_permission(code: str, body: UpdatePermission, me: AuthPrincipal = Depends(require("permission.manage"))):
    _require_platform(me)
    with db.transaction() as c:
        p = db.one(c, "SELECT code, description, scope FROM dbo.permissions WHERE code = :c", c=code)
        if not p:
            raise ApiException.not_found("Permission")
        db.execute(c, "UPDATE dbo.permissions SET description = :d, scope = :s WHERE code = :c",
                   d=body.description.strip(), s=body.scope, c=code)
        if body.scope == "PLATFORM":
            db.execute(c, "DELETE FROM dbo.role_permissions WHERE permission_code = :c", c=code)
            resolver.invalidate_all_roles()
        resolver.invalidate_catalog()
        dto = {"code": code, "description": body.description.strip(), "scope": body.scope}
        audit.record(c, me.tenant_id_or_none(), me.user_id, "PERMISSION_UPDATE", "PERMISSION", code, _perm_dto(p), dto)
        return envelope.ok(dto)


@router.delete("/permissions/{code}")
def delete_permission(code: str, me: AuthPrincipal = Depends(require("permission.manage"))):
    _require_platform(me)
    with db.transaction() as c:
        p = db.one(c, "SELECT code, description, scope FROM dbo.permissions WHERE code = :c", c=code)
        if not p:
            raise ApiException.not_found("Permission")
        uses = int(db.scalar(c, "SELECT (SELECT COUNT(*) FROM dbo.role_permissions WHERE permission_code = :c) "
                                "+ (SELECT COUNT(*) FROM dbo.menu_items WHERE required_permission_code = :c) "
                                "+ (SELECT COUNT(*) FROM dbo.menu_operations WHERE permission_code = :c)", c=code) or 0)
        if uses > 0:
            raise ApiException(ErrorCode.RESOURCE_IN_USE,
                               "Permission is assigned to roles or used by menus; remove those first")
        db.execute(c, "DELETE FROM dbo.permissions WHERE code = :c", c=code)
        resolver.invalidate_catalog()
        audit.record(c, me.tenant_id_or_none(), me.user_id, "PERMISSION_DELETE", "PERMISSION", code, _perm_dto(p), None)
    return envelope.ok(None)
