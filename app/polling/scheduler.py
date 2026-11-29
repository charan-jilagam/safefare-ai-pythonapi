"""Background pollers (VendorPoller): realtime state every N seconds per tenant with an active vendor account. With several
instances enable polling on ONE only (FLEET_POLLING_ENABLED)."""
from __future__ import annotations

import logging
import threading

from .. import db
from ..common.audit import request_id_var
from ..config import get_settings
from ..vendor import credentials

log = logging.getLogger(__name__)


def tenants_with_vendor() -> list[int]:
    with db.read_only() as conn:
        ids = [r["tenant_id"] for r in db.rows(conn, "SELECT DISTINCT tenant_id FROM dbo.vendor_accounts "
                                                       "WHERE status = 'ACTIVE'")]
        if not ids and get_settings().vendor_default_api_key:   # single-key deployments: every active tenant
            ids = [r["id"] for r in db.rows(conn, "SELECT id FROM dbo.tenants WHERE status = 'ACTIVE'")]
    return [t for t in ids if credentials.resolve(t)]


def poll_realtime() -> None:
    from ..modules import monitor
    request_id_var.set("poll-realtime")
    for tenant_id in tenants_with_vendor():
        try:
            monitor.realtime(tenant_id, None)
        except Exception as e:  # one tenant's failure never stops the others
            log.warning("Realtime poll failed for tenant %s: %s", tenant_id, e)


class Pollers:
    """One daemon thread per job so a slow job never delays another (Spring used a 5-thread scheduler)."""

    def __init__(self):
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def _loop(self, name: str, interval: float, fn) -> None:
        if self._stop.wait(interval):          # initial delay = interval, like @Scheduled(initialDelay=...)
            return
        while not self._stop.is_set():
            try:
                fn()
            except Exception:
                log.exception("poller %s crashed; continuing", name)
            if self._stop.wait(interval):      # fixed delay between runs
                return

    def start(self) -> None:
        s = get_settings()
        jobs = [("realtime", s.td("polling_realtime_interval").total_seconds(), poll_realtime)]
        for name, interval, fn in jobs:
            t = threading.Thread(target=self._loop, args=(name, interval, fn), name=f"poll-{name}", daemon=True)
            t.start()
            self._threads.append(t)
        log.info("pollers started: %s", [j[0] for j in jobs])

    def stop(self) -> None:
        self._stop.set()
