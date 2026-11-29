from __future__ import annotations

from dataclasses import dataclass, field

from ..common.errors import ApiException, ErrorCode

ALL_TENANTS = 0


@dataclass(frozen=True)
class AuthPrincipal:
    user_id: int
    home_tenant_id: int | None
    selected_tenant_id: int | None
    all_tenants: bool
    role_id: int
    role_code: str
    permissions: frozenset[str] = field(default_factory=frozenset)

    @staticmethod
    def of(user_id, home_tenant_id, selected_tenant_id, role_id, role_code, permissions, all_tenants=False):
        # platform users may act on a selected tenant; tenant users are pinned to their own
        selected = selected_tenant_id if home_tenant_id is None else None
        all_t = home_tenant_id is None and selected is None and all_tenants
        return AuthPrincipal(user_id, home_tenant_id, selected, all_t, role_id, role_code, frozenset(permissions))

    @property
    def is_platform(self) -> bool:
        return self.home_tenant_id is None

    def tenant_id_or_none(self) -> int | None:
        return self.home_tenant_id if self.home_tenant_id is not None else self.selected_tenant_id

    @property
    def tenant_id(self) -> int:
        """Tenant to scope by; 0 (ALL_TENANTS) for a platform admin reading across tenants."""
        t = self.tenant_id_or_none()
        if t is not None:
            return t
        if self.all_tenants:
            return ALL_TENANTS
        raise ApiException(ErrorCode.TENANT_REQUIRED)

    def require_tenant(self) -> int:
        t = self.tenant_id_or_none()
        if t is None:
            raise ApiException(ErrorCode.TENANT_REQUIRED)
        return t

    def has(self, permission: str) -> bool:
        return permission in self.permissions
