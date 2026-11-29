"""Menu administration (/api/v1/menus, menu.manage): the global navigation tree."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from .. import db
from ..common import audit, envelope
from ..common.errors import ApiException, ErrorCode
from ..security.deps import require
from ..security.principal import AuthPrincipal

router = APIRouter(prefix="/api/v1/menus", tags=["menus"], dependencies=[Depends(require("menu.manage"))])
COLS = ("id, parent_id, menu_key, title, route_key, route_path, icon, required_permission_code, sort_order, "
        "is_visible, is_active")


def _node(m: dict) -> dict:
    return {"id": m["id"], "parentId": m["parent_id"], "menuKey": m["menu_key"], "title": m["title"],
            "routeKey": m["route_key"], "routePath": m["route_path"], "icon": m["icon"],
            "requiredPermissionCode": m["required_permission_code"], "sortOrder": m["sort_order"] or 0,
            "visible": bool(m["is_visible"]), "active": bool(m["is_active"]), "children": []}


class MenuItemRequest(BaseModel):
    parentId: int | None = None
    menuKey: str = Field(pattern=r"^[a-z0-9._-]{1,100}$")
    title: str = Field(min_length=1, max_length=120)
    routeKey: str | None = Field(None, max_length=100)
    routePath: str | None = Field(None, max_length=255, pattern=r"^/.*")
    icon: str | None = Field(None, max_length=100)
    requiredPermissionCode: str | None = Field(None, max_length=60)
    sortOrder: int | None = None
    visible: bool | None = None
    active: bool | None = None


def _load(conn, mid: int) -> dict:
    m = db.one(conn, f"SELECT {COLS} FROM dbo.menu_items WHERE id = :i", i=mid)
    if not m:
        raise ApiException.not_found("Menu item")
    return m


def _tree(conn) -> list[dict]:
    items = db.rows(conn, f"SELECT {COLS} FROM dbo.menu_items ORDER BY sort_order, id")
    nodes = {m["id"]: _node(m) for m in items}
    roots = []
    for m in items:
        if m["parent_id"] is None:
            roots.append(nodes[m["id"]])
        elif m["parent_id"] in nodes:
            nodes[m["parent_id"]]["children"].append(nodes[m["id"]])
    return roots


def _validate_parent(conn, item_id, parent_id):
    parents = {r["id"]: r["parent_id"] for r in db.rows(conn, "SELECT id, parent_id FROM dbo.menu_items")}
    if parent_id not in parents:
        raise ApiException(ErrorCode.INVALID_PARENT, "Parent menu item does not exist")
    cur, seen = parent_id, set()
    while cur is not None and cur not in seen:
        if cur == item_id:
            raise ApiException(ErrorCode.INVALID_PARENT, "Parent would create a cycle")
        seen.add(cur)
        cur = parents.get(cur)


def _values(conn, item_id, req: MenuItemRequest) -> dict:
    if req.parentId is not None:
        _validate_parent(conn, item_id, req.parentId)
    if req.requiredPermissionCode is not None and not db.one(
            conn, "SELECT code FROM dbo.permissions WHERE code = :c", c=req.requiredPermissionCode):
        raise ApiException(ErrorCode.INVALID_REFERENCE, "Unknown permission code")
    return {"parent_id": req.parentId, "menu_key": req.menuKey, "title": req.title.strip(), "route_key": req.routeKey,
            "route_path": req.routePath, "icon": req.icon, "required_permission_code": req.requiredPermissionCode,
            "sort_order": 0 if req.sortOrder is None else req.sortOrder,
            "is_visible": 1 if req.visible is None or req.visible else 0,
            "is_active": 1 if req.active is None or req.active else 0}


@router.get("")
def all_menus():
    with db.read_only() as c:
        return envelope.listing(_tree(c))


@router.get("/{mid}")
def get_menu(mid: int):
    with db.read_only() as c:
        return envelope.ok(_node(_load(c, mid)))


@router.post("")
def create_menu(body: MenuItemRequest, me: AuthPrincipal = Depends(require("menu.manage"))):
    with db.transaction() as c:
        vals = _values(c, None, body)
        mid = db.insert_returning_id(c, "menu_items", vals)
        audit.record(c, me.tenant_id_or_none(), me.user_id, "MENU_CREATE", "MENU_ITEM", mid, None, body.model_dump())
        return envelope.created(_node(_load(c, mid)))


@router.put("/{mid}")
def update_menu(mid: int, body: MenuItemRequest, me: AuthPrincipal = Depends(require("menu.manage"))):
    with db.transaction() as c:
        _load(c, mid)
        vals = _values(c, mid, body)
        sets = ", ".join(f"{k} = :{k}" for k in vals)
        db.execute(c, f"UPDATE dbo.menu_items SET {sets} WHERE id = :_id", _id=mid, **vals)
        audit.record(c, me.tenant_id_or_none(), me.user_id, "MENU_UPDATE", "MENU_ITEM", mid, None, body.model_dump())
        return envelope.ok(_node(_load(c, mid)))


@router.delete("/{mid}")
def delete_menu(mid: int, me: AuthPrincipal = Depends(require("menu.manage"))):
    with db.transaction() as c:
        m = _load(c, mid)
        if db.one(c, "SELECT id FROM dbo.menu_items WHERE parent_id = :i", i=mid):
            raise ApiException(ErrorCode.MENU_HAS_CHILDREN)
        db.execute(c, "DELETE FROM dbo.menu_items WHERE id = :i", i=mid)
        audit.record(c, me.tenant_id_or_none(), me.user_id, "MENU_DELETE", "MENU_ITEM", mid,
                     {"menuKey": m["menu_key"]}, None)
    return envelope.ok(None)
