"""Effective permissions, read from the DB per request and cached for permission-cache-ttl."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Generic, TypeVar

from .. import db
from ..config import get_settings

T = TypeVar("T")
ADMIN_ROLE = "ADMIN"
DRIVER_APP = "driver.app"
SCOPE_TENANT, SCOPE_PLATFORM = "TENANT", "PLATFORM"


@dataclass(frozen=True)
class UserAccess:
    user_id: int
    tenant_id: int | None
    role_id: int
    role_code: str
    active: bool


@dataclass(frozen=True)
class Catalog:
    tenant_codes: frozenset[str]
    platform_codes: frozenset[str]


class _Cache(Generic[T]):
    def __init__(self):
        self._d: dict = {}
        self._lock = threading.Lock()

    def get(self, key, loader: Callable[[], T], ttl: float) -> T:
        now = time.monotonic()
        with self._lock:
            e = self._d.get(key)
            if e and e[1] > now:
                return e[0]
        value = loader()
        with self._lock:
            self._d[key] = (value, now + ttl)
        return value

    def pop(self, key):
        with self._lock:
            self._d.pop(key, None)

    def clear(self):
        with self._lock:
            self._d.clear()


class PermissionResolver:
    def __init__(self):
        self._users, self._roles, self._tenants, self._catalog = _Cache(), _Cache(), _Cache(), _Cache()

    @property
    def _ttl(self) -> float:
        return get_settings().td("permission_cache_ttl").total_seconds()

    def user(self, user_id: int) -> UserAccess | None:
        def load():
            with db.read_only() as c:
                r = db.one(c, "SELECT u.id, u.tenant_id, u.role_id, r.code, u.status, u.deleted_at FROM dbo.users u "
                              "JOIN dbo.roles r ON r.role_id = u.role_id WHERE u.id = :id", id=user_id)
            if not r:
                return None
            return UserAccess(r["id"], r["tenant_id"], r["role_id"], r["code"],
                              r["status"] == "ACTIVE" and r["deleted_at"] is None)
        return self._users.get(user_id, load, self._ttl)

    def catalog(self) -> Catalog:
        def load():
            with db.read_only() as c:
                rs = db.rows(c, "SELECT code, scope FROM dbo.permissions")
            return Catalog(frozenset(r["code"] for r in rs if r["scope"] == SCOPE_TENANT),
                           frozenset(r["code"] for r in rs if r["scope"] == SCOPE_PLATFORM))
        return self._catalog.get("c", load, self._ttl)

    def platform_permissions(self) -> frozenset[str]:
        c = self.catalog()
        return frozenset((c.tenant_codes | c.platform_codes) - {DRIVER_APP})

    def tenant_role_permissions(self, tenant_id: int, role_id: int, role_code: str) -> frozenset[str]:
        if role_code == ADMIN_ROLE:
            return frozenset(self.catalog().tenant_codes - {DRIVER_APP})

        def load():
            with db.read_only() as c:
                codes = {r["permission_code"] for r in db.rows(
                    c, "SELECT permission_code FROM dbo.role_permissions WHERE tenant_id = :t AND role_id = :r",
                    t=tenant_id, r=role_id)}
            return frozenset(codes & self.catalog().tenant_codes)   # a platform code never leaks into a tenant role
        return self._roles.get(f"{tenant_id}:{role_id}", load, self._ttl)

    def effective(self, u: UserAccess) -> frozenset[str]:
        return self.platform_permissions() if u.tenant_id is None else \
            self.tenant_role_permissions(u.tenant_id, u.role_id, u.role_code)

    def is_tenant_active(self, tenant_id: int) -> bool:
        def load():
            with db.read_only() as c:
                return db.scalar(c, "SELECT status FROM dbo.tenants WHERE id = :id", id=tenant_id) == "ACTIVE"
        return self._tenants.get(tenant_id, load, self._ttl)

    # invalidation ------------------------------------------------------------------------------------------
    def invalidate_user(self, user_id: int): self._users.pop(user_id)
    def invalidate_role(self, tenant_id: int, role_id: int): self._roles.pop(f"{tenant_id}:{role_id}")
    def invalidate_all_roles(self): self._roles.clear()
    def invalidate_tenant(self, tenant_id: int): self._tenants.pop(tenant_id)

    def invalidate_catalog(self):
        self._catalog.clear()
        self._roles.clear()


resolver = PermissionResolver()
