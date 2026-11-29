"""Background pollers (VendorPoller): realtime state every N seconds per tenant with an active vendor account. With several
instances enable polling on ONE only (FLEET_POLLING_ENABLED)."""
from __future__ import annotations

import datetime as dt  # noqa: F401
import logging
import threading

from .. import db
from ..common.audit import request_id_var
from ..common.times import now as times_now, to_db as times_db
from ..config import get_settings
from ..vendor import credentials

log = logging.getLogger(__name__)
MAX_EXPORTS_PER_RUN = 50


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


_alarms_fetched_until: dict[str, "dt.datetime"] = {}
PAGE_SIZE = 100


def alarm_window_start(fetched_until, now, lookback, catchup):
    floor = now - catchup
    start = (floor if fetched_until is None else fetched_until) - lookback
    return floor if start < floor else start


def poll_alarm_pages(tenant_id: int, kind: str, frm, to, device_ids: list[int]) -> bool:
    """Fetch every page of the window (each page is stored by the search). False = not fully fetched from the vendor."""
    from ..modules import alarms
    s = get_settings()
    for page in range(1, s.polling_max_alarm_pages + 1):
        res = alarms.poll_search(tenant_id, kind, frm, to, device_ids, page, PAGE_SIZE)
        if res.info.source != "VENDOR":
            log.warning("%s alarm poll for tenant %s got no vendor data (page %s, %s); retrying next run", kind,
                        tenant_id, page, res.info.fallback_reason)
            return False
        if page * PAGE_SIZE >= (res.total or 0):
            return True
    log.warning("%s alarm poll for tenant %s stopped after %s pages; raise polling_max_alarm_pages", kind, tenant_id,
                s.polling_max_alarm_pages)
    return True


def poll_alarms() -> None:
    from ..common import times
    from ..modules import alarms, devices_repo
    request_id_var.set("poll-alarms")
    s = get_settings()
    lookback, catchup = s.td("polling_alarm_lookback"), s.td("polling_alarm_catchup")
    to = times.now()
    for tenant_id in tenants_with_vendor():
        try:
            with db.read_only() as c:
                ids = [d["id"] for d in devices_repo.linked(devices_repo.find_all_active(c, tenant_id))]
        except Exception as e:
            log.warning("Alarm poll could not list devices for tenant %s: %s", tenant_id, e)
            continue
        for kind in (alarms.AI, alarms.ROUTINE):
            key = f"{tenant_id}:{kind}"
            frm = alarm_window_start(_alarms_fetched_until.get(key), to, lookback, catchup)
            complete = True
            for i in range(0, len(ids), s.vendor_max_query_devices):
                batch = ids[i:i + s.vendor_max_query_devices]
                try:
                    complete &= poll_alarm_pages(tenant_id, kind, frm, to, batch)
                except Exception as e:
                    complete = False
                    log.warning("%s alarm poll failed for tenant %s (%s .. %s), retried next run: %s", kind, tenant_id,
                                frm, to, e)
            if complete:
                _alarms_fetched_until[key] = to


def poll_trips() -> None:
    from ..common import times
    from ..modules import devices_repo, trip_builder
    request_id_var.set("poll-trips")
    floor = times.now() - get_settings().td("polling_trip_lookback")
    for tenant_id in tenants_with_vendor():
        try:
            with db.read_only() as c:
                linked = devices_repo.linked(devices_repo.find_all_active(c, tenant_id))
        except Exception as e:
            log.warning("Trip poll failed for tenant %s: %s", tenant_id, e)
            continue
        for d in linked:
            try:
                trip_builder.build(tenant_id, d, floor)
            except Exception as e:
                log.warning("Trip poll failed for device %s of tenant %s: %s", d["id"], tenant_id, e)


def poll_exports() -> None:
    """Same check as GET /video/exports/{id}: READY (with url), FAILED, or still UPLOADING."""
    from ..modules import video
    request_id_var.set("poll-exports")
    cfg = get_settings()
    after = times_now() - cfg.td("polling_export_max_age")
    for tenant_id in tenants_with_vendor():
        try:
            with db.read_only() as c:
                ids = [r["id"] for r in db.rows(
                    c, "SELECT id FROM dbo.video_export_jobs WHERE tenant_id = :t AND status IN ('REQUESTED', 'UPLOADING') "
                       "AND vendor_uuid IS NOT NULL AND created_at >= :a ORDER BY created_at, id", t=tenant_id,
                    a=times_db(after))][:MAX_EXPORTS_PER_RUN]
        except Exception as e:
            log.warning("Video export poll failed for tenant %s: %s", tenant_id, e)
            continue
        for jid in ids:
            try:
                video.export_status(tenant_id, jid)
            except Exception as e:
                log.warning("Video export %s poll failed for tenant %s: %s", jid, tenant_id, e)


def poll_dispatch_gps() -> None:
    """Auto start / complete dispatches from GPS (DispatchGpsScheduler). Needs no vendor account: reads stored positions."""
    from ..modules import dispatch_gps
    request_id_var.set("dispatch-gps")
    n = dispatch_gps.run_once(times_now())
    if n:
        log.info("Dispatch GPS run: %s change(s)", n)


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
        jobs = [("realtime", s.td("polling_realtime_interval").total_seconds(), poll_realtime),
                ("alarms", s.td("polling_alarm_interval").total_seconds(), poll_alarms),
                ("trips", s.td("polling_trip_interval").total_seconds(), poll_trips),
                ("exports", s.td("polling_export_interval").total_seconds(), poll_exports)]
        if s.dispatch_gps_enabled:
            jobs.append(("dispatch-gps", s.td("dispatch_gps_interval").total_seconds(), poll_dispatch_gps))
        for name, interval, fn in jobs:
            t = threading.Thread(target=self._loop, args=(name, interval, fn), name=f"poll-{name}", daemon=True)
            t.start()
            self._threads.append(t)
        log.info("pollers started: %s", [j[0] for j in jobs])

    def stop(self) -> None:
        self._stop.set()
