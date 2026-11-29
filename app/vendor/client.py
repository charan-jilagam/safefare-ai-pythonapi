"""HTTP client for the GPSTrackTech / BSJ API (BSJ_API_EN PDF). Sends the documented common headers (key, version,
Accept-Language) and classifies every outcome into a VendorStatus. It never retries: several vendor GET endpoints are
destructive (1.3, 2.3, 6.3, 8.x), so retry policy belongs to the caller. The key is never logged."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any, Callable, Mapping
from urllib.parse import urljoin

import httpx

from ..config import get_settings
from . import credentials as creds_mod
from .status import VendorResult, VendorStatus

log = logging.getLogger(__name__)
_RETRY_IN = re.compile(r"retry in ([0-9]+) second", re.I)
DEFAULT_COOLDOWN = 60.0
MAX_COOLDOWN = 600.0

_CODE_STATUS = {200: VendorStatus.SUCCESS, 400: VendorStatus.BAD_REQUEST, 401: VendorStatus.PERMISSION_DENIED,
                500: VendorStatus.VENDOR_FAILURE, 503: VendorStatus.RATE_LIMITED, 504: VendorStatus.AUTH_FAILED,
                505: VendorStatus.VENDOR_TIMEOUT}


def retry_after(message: str | None) -> float:
    """The wait the vendor asks for (+1 s), else DEFAULT_COOLDOWN; at most 10 minutes."""
    if message:
        m = _RETRY_IN.search(message)
        if m:
            return min(float(int(m.group(1)) + 1), MAX_COOLDOWN)
    return DEFAULT_COOLDOWN


def interpret(http_status: int, body: bytes) -> VendorResult:
    """Classify one HTTP response. `data` is returned as parsed JSON (dicts/lists)."""
    if http_status >= 500:
        return VendorResult.failure(VendorStatus.HTTP_SERVER_ERROR, http_status, None, None, True)
    if http_status >= 400:
        return VendorResult.failure(VendorStatus.HTTP_CLIENT_ERROR, http_status, None, None, True)
    try:
        root = json.loads(body)
    except (ValueError, TypeError):
        return VendorResult.failure(VendorStatus.INVALID_RESPONSE, http_status, None, "Body is not JSON", True)
    if not isinstance(root, dict) or not isinstance(root.get("code"), int) or isinstance(root.get("code"), bool):
        return VendorResult.failure(VendorStatus.INVALID_RESPONSE, http_status, None, "Missing envelope code", True)
    code = root["code"]
    msg = root.get("msg") if isinstance(root.get("msg"), str) else None
    status = _CODE_STATUS.get(code, VendorStatus.UNKNOWN_CODE)
    if status is not VendorStatus.SUCCESS:
        return VendorResult.failure(status, http_status, code, msg, True)
    total = root.get("total")
    total = int(total) if isinstance(total, (int, float)) and not isinstance(total, bool) else None
    return VendorResult.success(root.get("data"), total)


class VendorClient:
    def __init__(self, transport: httpx.BaseTransport | None = None,
                 resolver: Callable[[int], creds_mod.VendorCredentials | None] | None = None):
        s = get_settings()
        self._http = httpx.Client(timeout=httpx.Timeout(s.vendor_read_timeout, connect=s.vendor_connect_timeout),
                                  transport=transport)
        self._resolve = resolver or creds_mod.resolve
        self._cooldowns: dict[str, float] = {}
        self._lock = threading.Lock()

    # public API -------------------------------------------------------------------------------------------
    def get(self, tenant_id: int, path: str, query: Mapping[str, Any] | None = None) -> VendorResult:
        return self._call(tenant_id, "GET", path, query or {}, None, None)

    def post(self, tenant_id: int, path: str, body: Any = None) -> VendorResult:
        return self._call(tenant_id, "POST", path, {}, body, None)

    def post_form(self, tenant_id: int, path: str, data: Mapping[str, Any], files: Mapping[str, Any]) -> VendorResult:
        return self._call(tenant_id, "POST", path, {}, data, files)

    # internals --------------------------------------------------------------------------------------------
    def _call(self, tenant_id: int, method: str, path: str, query: Mapping[str, Any], body: Any,
              files: Mapping[str, Any] | None) -> VendorResult:
        creds = self._resolve(tenant_id)
        if creds is None:
            return VendorResult.not_configured()
        cooldown_key = f"{tenant_id} {path}"
        with self._lock:
            until = self._cooldowns.get(cooldown_key)
            if until is not None:
                if time.monotonic() < until:
                    return VendorResult.failure(VendorStatus.RATE_LIMITED, None, 503, "Rate limited", False)
                self._cooldowns.pop(cooldown_key, None)
        s = get_settings()
        url = urljoin(creds.base_url.rstrip("/") + "/", path.lstrip("/"))
        headers = {"key": creds.key, "version": creds.api_version or s.vendor_api_version,
                   "Accept-Language": s.vendor_language, "Accept": "application/json"}
        params = {k: v for k, v in query.items() if v is not None}
        started = time.monotonic()
        try:
            if files is not None:
                resp = self._http.request(method, url, params=params, headers=headers, data=body, files=files)
            elif body is not None:
                resp = self._http.request(method, url, params=params, headers=headers, json=body)
            else:
                resp = self._http.request(method, url, params=params, headers=headers)
            result = interpret(resp.status_code, resp.content)
        except httpx.ConnectTimeout as e:
            result = VendorResult.failure(VendorStatus.NETWORK_ERROR, None, None, type(e).__name__, False)
        except httpx.ConnectError as e:
            result = VendorResult.failure(VendorStatus.NETWORK_ERROR, None, None, type(e).__name__, False)
        except httpx.TimeoutException as e:
            result = VendorResult.failure(VendorStatus.TIMEOUT, None, None, type(e).__name__, True)
        except httpx.TransportError as e:   # reset after the request was written: outcome unknown
            result = VendorResult.failure(VendorStatus.NETWORK_ERROR, None, None, type(e).__name__, True)
        log.info("vendor %s %s -> %s http=%s code=%s (%d ms)", method, path, result.status.name, result.http_status,
                 result.vendor_code, (time.monotonic() - started) * 1000)
        if not result.is_success and result.vendor_message:
            log.warning("vendor %s %s message: %.200s", method, path, result.vendor_message)
        if result.status is VendorStatus.RATE_LIMITED and result.vendor_code == 503:
            wait = retry_after(result.vendor_message)
            with self._lock:
                self._cooldowns[cooldown_key] = time.monotonic() + wait
            log.warning("vendor %s %s rate limited for tenant %s: no calls for %d s", method, path, tenant_id, wait)
        return result

    def close(self) -> None:
        self._http.close()


_client: VendorClient | None = None


def get_client() -> VendorClient:
    global _client
    if _client is None:
        _client = VendorClient()
    return _client


def set_client(c: VendorClient | None) -> None:
    global _client
    _client = c
