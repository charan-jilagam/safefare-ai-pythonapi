import datetime as dt

import httpx
from sqlalchemy import text

from app import db
from app.common import times
from app.modules import devices_repo, trip_builder as tb
from tests.test_monitor import install


def P(minutes, lat, speed, base):
    return tb.Point(base + dt.timedelta(minutes=minutes), lat, 77.5, speed)


def test_segments_split_on_stop_gap_and_min_distance():
    base = dt.datetime(2026, 10, 31, 6, 0, tzinfo=dt.timezone.utc)
    pts = [P(0, 12.900, 0, base), P(1, 12.905, 40, base), P(2, 12.910, 40, base), P(3, 12.915, 40, base),
           P(4, 12.915, 0, base),
           P(20, 12.915, 0, base),                       # 16 min stationary -> first trip ends
           P(21, 12.920, 30, base), P(22, 12.9245, 30, base)]   # ~0.5 km -> kept (open)
    segs = tb.segments(pts, base + dt.timedelta(minutes=23))
    assert len(segs) == 2
    first = segs[0]
    assert first.end is not None and first.distance_km > 1 and first.max_speed == 40 and first.driving_seconds > 0
    assert segs[1].end is None                          # still within 5 min of "now" -> in progress
    tiny = tb.segments([P(0, 12.9, 10, base), P(1, 12.9001, 10, base)], base + dt.timedelta(hours=1))
    assert tiny == []                                   # < 0.2 km


def test_build_writes_once_from_vendor_track(with_devices):
    now = times.now()
    vend_tz = dt.timezone(dt.timedelta(hours=5, minutes=30))
    pts = []
    for i in range(6):
        t = (now - dt.timedelta(minutes=40) + dt.timedelta(minutes=i)).astimezone(vend_tz).strftime("%Y-%m-%d %H:%M:%S")
        pts.append({"devTime": t, "lat": 12.90 + i * 0.004, "lon": 77.5, "speed": 40, "positionState": 1})

    def vendor(req: httpx.Request):
        return httpx.Response(200, json={"code": 200, "msg": "ok", "data": {"trackList": pts}})
    install(vendor)
    with db.read_only() as c:
        dev = devices_repo.linked(devices_repo.find_all_active(c, 1))[0]
    assert tb.build(1, dev, now - dt.timedelta(hours=24)) == 1
    with with_devices.begin() as c:
        row = c.execute(text("SELECT distance_km, end_time FROM dbo.trips")).one()
    assert float(row[0]) > 0.5 and row[1] is not None
    tb.build(1, dev, now - dt.timedelta(hours=24))      # second run continues after the last trip: no duplicate
    with with_devices.begin() as c:
        assert c.execute(text("SELECT COUNT(*) FROM dbo.trips")).scalar() == 1
