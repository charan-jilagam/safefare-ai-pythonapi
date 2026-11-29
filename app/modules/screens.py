"""Menus and screens (dbo.menu_items / dbo.menu_operations): the caller's navigation tree and per-screen operations."""
from __future__ import annotations

from typing import Any

from .. import db


def _menus(conn) -> list[dict]:
    return db.rows(conn, "SELECT id, parent_id, menu_key, title, route_key, route_path, icon, required_permission_code, "
                         "sort_order, is_visible, is_active FROM dbo.menu_items ORDER BY sort_order, id")


def _ops_by_menu(conn) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    for o in db.rows(conn, "SELECT menu_id, operation, permission_code, label, sort_order FROM dbo.menu_operations "
                           "ORDER BY menu_id, sort_order, id"):
        out.setdefault(o["menu_id"], []).append(o)
    return out


def _node(m: dict) -> dict:
    return {"id": m["id"], "parentId": m["parent_id"], "menuKey": m["menu_key"], "title": m["title"],
            "routeKey": m["route_key"], "routePath": m["route_path"], "icon": m["icon"],
            "requiredPermissionCode": m["required_permission_code"], "sortOrder": m["sort_order"],
            "visible": bool(m["is_visible"]), "active": bool(m["is_active"]), "children": []}


def _tree(items: list[dict]) -> list[dict]:
    nodes = {m["id"]: _node(m) for m in items}
    roots = []
    for m in items:
        if m["parent_id"] is None:
            roots.append(nodes[m["id"]])
        elif m["parent_id"] in nodes:
            nodes[m["parent_id"]]["children"].append(nodes[m["id"]])
    return roots


def _prune(nodes: list[dict]) -> list[dict]:
    """Drop folders (no route) left without visible children."""
    out = []
    for n in nodes:
        n["children"] = _prune(n["children"])
        if n["routePath"] or n["children"]:
            out.append(n)
    return out


def menus_for_user(conn, held: frozenset[str]) -> list[dict]:
    items = [m for m in _menus(conn) if m["is_active"] and m["is_visible"]
             and (m["required_permission_code"] is None or m["required_permission_code"] in held)]
    return _prune(_tree(items))


def screens_for(conn, held: frozenset[str]) -> list[dict]:
    """Screens the caller may open, each with the operations they hold; READ-only screens are flagged readOnly."""
    ops = _ops_by_menu(conn)
    screens = []
    for m in _menus(conn):
        if not m["is_active"] or not m["is_visible"]:
            continue
        if m["required_permission_code"] and m["required_permission_code"] not in held:
            continue
        allowed = [{"operation": o["operation"], "permissionCode": o["permission_code"], "label": o["label"],
                    "allowed": o["permission_code"] in held} for o in ops.get(m["id"], [])]
        has_read = any(a["operation"] == "READ" for a in allowed)
        if has_read and not any(a["allowed"] and a["operation"] == "READ" for a in allowed):
            continue
        read_only = not any(a["allowed"] and a["operation"] != "READ" for a in allowed)
        by_label: dict[str, dict[str, bool]] = {}
        for a in allowed:
            if a["operation"] != "ACTION":
                d = by_label.setdefault(a["label"], {})
                d[a["operation"]] = d.get(a["operation"], False) or a["allowed"]
        resources = [{"label": lb, "read": d.get("READ"), "create": d.get("CREATE"), "update": d.get("UPDATE"),
                      "delete": d.get("DELETE")} for lb, d in by_label.items()]
        screens.append({"menuKey": m["menu_key"], "title": m["title"], "routePath": m["route_path"], "icon": m["icon"],
                        "parentId": m["parent_id"], "readOnly": read_only, "resources": resources, "operations": allowed})
    return screens


def my_permissions(conn, me) -> dict[str, Any]:
    return {"userId": me.user_id, "platform": me.is_platform, "homeTenantId": me.home_tenant_id,
            "tenantId": me.tenant_id_or_none(), "roleId": me.role_id, "roleCode": me.role_code,
            "permissions": sorted(me.permissions), "screens": screens_for(conn, me.permissions)}
