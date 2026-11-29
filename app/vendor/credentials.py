"""Finds the active vendor account of a tenant and resolves its key. A tenant without a vendor_accounts row falls
back to BSJ_API_KEY / FLEET_VENDOR_BASE_URL (single-account deployments)."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass

from .. import db
from ..config import get_settings

log = logging.getLogger(__name__)
ENV_PREFIX = "env:"


@dataclass(frozen=True)
class VendorCredentials:
    base_url: str
    api_version: str | None
    key: str


def resolve(tenant_id: int) -> VendorCredentials | None:
    s = get_settings()
    if not s.vendor_enabled:
        return None
    try:
        with db.read_only() as conn:
            active = db.rows(conn, "SELECT id, base_url, api_version, secret_ref FROM dbo.vendor_accounts "
                                   "WHERE tenant_id = :t AND status = 'ACTIVE'", t=tenant_id)
    except Exception:  # DB unavailable: still allow the default key
        log.exception("vendor_accounts lookup failed")
        active = []
    if len(active) > 1:
        log.error("Tenant %s has %s active vendor accounts; vendor calls disabled", tenant_id, len(active))
        return None
    if not active:
        if s.vendor_default_api_key:
            return VendorCredentials(s.vendor_base_url, None, s.vendor_default_api_key.strip())
        return None
    acc = active[0]
    ref = acc.get("secret_ref") or ""
    if not ref.startswith(ENV_PREFIX):
        return None
    key = os.environ.get(ref[len(ENV_PREFIX):]) or (
        s.vendor_default_api_key if ref[len(ENV_PREFIX):] == "BSJ_API_KEY" else "")
    if not key or not key.strip():
        return None
    return VendorCredentials(acc["base_url"] or s.vendor_base_url, acc.get("api_version"), key.strip())
