import datetime as dt
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db
from app.main import create_app
from app.modules import safety
from tests.test_dispatch import PERMS, driver_headers
from tests.test_monitor import headers

B = "/safe-fare/api/v1"


def _utc():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0, tzinfo=None)


def seed(eng):
    now = _utc()
    with eng.begin() as c:
        for p in PERMS + ["alarm.read", "alarm.handle"]:
            c.execute(text("INSERT INTO dbo.permissions VALUES (:p,'','TENANT')"), {"p": p})
        c.execute(text("INSERT INTO dbo.alarm_types (id, code, label, category, default_severity, is_active) VALUES "
                       "(7,'DROWSY','Drowsy',1,1,1), (30,'OVERSPEED','Overspeed',3,3,1), (100001,'PAX','Pax',3,3,1)"))
        c.execute(text("INSERT INTO dbo.drivers (tenant_id, user_id, name, status) VALUES (1, NULL, 'Ravi', 'ACTIVE'), "
                       "(1, NULL, 'Quiet', 'ACTIVE')"))
        c.execute(text("INSERT INTO dbo.device_driver_assignments (tenant_id, device_id, driver_id, assigned_from) "
                       "VALUES (1, 1, 1, '2020-01-01 00:00:00')"))
        c.execute(text("INSERT INTO dbo.trips (tenant_id, device_id, driver_id, start_time, distance_km) "
                       "VALUES (1, 1, 1, :t, 200)"), {"t": now - dt.timedelta(hours=5)})
        rows = [("A1", 7, 1, "RESOLVED", "FALSE_POSITIVE", 12.0, 77.0), ("A2", 7, 1, "NEW", None, 12.001, 77.001),
                ("A3", 30, 3, "DISMISSED", None, 13.5, 78.5), ("A4", 100001, 3, "NEW", None, 12.0, 77.0)]
        for i, (vid, ty, sev, st, oc, lat, lon) in enumerate(rows):
            at = now - dt.timedelta(hours=2, minutes=i)
            c.execute(text("INSERT INTO dbo.alarms (tenant_id, device_id, alarm_type_id, vendor_alarm_id, alarm_time, severity, "
                           "handling_status, handling_outcome, handled_at, lat, lon, ingested_at) VALUES (1, 1, :ty, :v, :at, :sev, "
                           ":st, :oc, :h, :lat, :lon, :at)"),
                      {"ty": ty, "v": vid, "at": at, "sev": sev, "st": st, "oc": oc, "lat": lat, "lon": lon,
                       "h": at + dt.timedelta(minutes=10) if st in ("RESOLVED", "DISMISSED") else None})


def test_score_math():
    assert safety.score_value(0, None) == Decimal("100.0")
    assert safety.score_value(20, Decimal(200)) == Decimal("90.0")          # 20*100/200 = 10 points off
    assert safety.score_value(20, Decimal(10)) == Decimal("80.0")           # distance floor of 100 km
    assert safety.score_value(1000, Decimal(100)) == Decimal("0.0")
    assert [safety.grade(Decimal(x)) for x in ("95", "80", "65", "10")] == ["A", "B", "C", "D"]


def test_safety_endpoints(with_devices):
    seed(with_devices)
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    a = cl.get(f"{B}/safety/analytics", headers=h).json()["data"]
    assert a["totals"]["total"] == 3 and a["totals"]["resolved"] == 1 and a["totals"]["open"] == 1       # PAX excluded
    assert a["totals"]["severe"] == 2 and a["totals"]["avgResolutionMinutes"] == 10.0
    assert {s["label"] for s in a["bySeverity"]} == {"Severe", "General"}
    assert a["byType"][0]["label"] == "Drowsy" and a["byType"][0]["count"] == 2
    assert sum(x["count"] for x in a["byDay"]) == 3 and sum(x["count"] for x in a["byHour"]) == 3
    assert a["topVehicles"][0]["name"] == "bus-1" and a["topVehicles"][0]["penaltyPoints"] == 22
    assert a["topDrivers"][0]["name"] == "Ravi"
    fp = cl.get(f"{B}/safety/false-positives", headers=h).json()["data"]
    assert fp["handled"] == 2 and fp["falsePositives"] == 1 and fp["falsePositiveRate"] == 0.5
    assert fp["byAlarmType"][0]["name"] == "Drowsy" and fp["byDevice"][0]["terminalNo"] == "863000000001"
    hm = cl.get(f"{B}/safety/heatmap?cellDegrees=0.01", headers=h).json()["data"]
    assert hm["alarmCount"] == 3 and hm["truncated"] is False
    top = hm["cells"][0]
    assert top["count"] == 2 and top["severeCount"] == 2 and abs(top["lat"] - 12.005) < 1e-6
    assert cl.get(f"{B}/safety/heatmap?maxSeverity=1&south=13", headers=h).json()["data"]["alarmCount"] == 0
    assert cl.get(f"{B}/safety/heatmap?cellDegrees=5", headers=h).status_code == 400
    vs = cl.get(f"{B}/safety/scores/vehicles", headers=h).json()
    bus = next(x for x in vs["data"] if x["name"] == "bus-1")
    assert bus["penaltyPoints"] == 22 and bus["distanceKm"] == 200 and float(bus["score"]) == 89.0 and bus["grade"] == "B"
    ds = cl.get(f"{B}/safety/scores/drivers", headers=h).json()["data"]
    assert [d["name"] for d in ds] == ["Ravi", "Quiet"] and ds[1]["score"] == 100.0 and ds[1]["grade"] == "A"
    one = cl.get(f"{B}/drivers/1/safety-score", headers=h).json()["data"]
    assert one["score"]["name"] == "Ravi" and one["byType"][0]["label"] == "Drowsy"
    assert cl.get(f"{B}/drivers/99/safety-score", headers=h).status_code == 404
    ev = cl.get(f"{B}/drivers/1/safety-events", headers=h).json()
    assert ev["total"] == 3 and all(e["driverName"] == "Ravi" for e in ev["data"])
    assert cl.get(f"{B}/safety/analytics?from=2020-01-01T00:00:00Z&to=2022-01-01T00:00:00Z", headers=h).status_code == 400


def test_driver_app_safety_and_poll(with_devices):
    seed(with_devices)
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    dh = driver_headers(cl)          # Dan -> driver 1 (Ravi's row id 1 gets linked to the new user)
    D = f"{B}/driver"
    assert cl.get(f"{D}/safety-events", headers=dh).json()["total"] == 3
    assert cl.get(f"{D}/safety-score", headers=dh).json()["data"]["score"]["penaltyPoints"] == 22
    assert cl.get(f"{D}/safety-events", headers=h).status_code == 403
    p = cl.get(f"{D}/notifications/poll", headers=dh).json()["data"]
    assert p["hasNew"] is True and p["total"] == 4 and p["lastId"] == 4        # poll includes every alarm kind
    assert p["aiEvents"]["total"] == 2 and p["alarms"]["total"] == 2
    crit = next(s for s in p["aiEvents"]["bySeverity"] if s["severity"] == "CRITICAL")
    assert crit["count"] == 2 and crit["open"] == 1 and len(crit["items"]) == 2
    assert p["currentVehicle"]["vehicleName"] == "bus-1"
    n = cl.get(f"{D}/notifications/poll?afterId={p['lastId']}", headers=dh).json()["data"]
    assert n["hasNew"] is False and n["total"] == 0 and n["lastId"] == 4
    only = cl.get(f"{D}/notifications/poll?openOnly=true", headers=dh).json()["data"]
    assert only["total"] == 2
    assert cl.get(f"{D}/notifications/poll?limit=0", headers=dh).status_code == 400
