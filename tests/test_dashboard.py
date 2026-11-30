import datetime as dt

from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db
from app.main import create_app
from tests.test_dispatch import PERMS, body, iso, setup
from tests.test_safety import seed
from tests.test_monitor import headers

B = "/safe-fare/api/v1"


def _utc():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0, tzinfo=None)


def prepare(with_devices):
    seed(with_devices)
    now = _utc()
    with db.transaction() as c:
        for p in ("device.read", "driver.read", "user.read"):
            c.execute(text("INSERT OR IGNORE INTO dbo.permissions VALUES (:p,'','TENANT')"), {"p": p})
        c.execute(text("INSERT INTO dbo.device_latest_state (device_id, tenant_id, received_at, status_code, battery_pct) "
                       "VALUES (1, 1, :t, 1, 15)"), {"t": now})
        c.execute(text("UPDATE dbo.drivers SET licence_expires_on = :d WHERE id = 1"), {"d": now.date() + dt.timedelta(days=5)})
        c.execute(text("INSERT INTO dbo.geofences (tenant_id, name, shape_type) VALUES (1, 'Depot Alpha', 'CIRCLE')"))
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    r = cl.post(f"{B}/dispatches", json=body(now + dt.timedelta(hours=3), title="Morning Run"), headers=h)
    assert r.status_code == 201, r.text
    return cl, h


def test_dashboard(with_devices):
    cl, h = prepare(with_devices)
    v = cl.get(f"{B}/dashboard/vehicles", headers=h).json()["data"]
    assert v["total"] == 2 and v["driving"] == 1 and v["neverOnline"] == 1 and v["online"] == 1
    fs = cl.get(f"{B}/dashboard/fleet-status", headers=h).json()["data"]
    assert next(s for s in fs if s["status"] == "DRIVING")["percent"] == 50.0
    t = cl.get(f"{B}/dashboard/active-trips", headers=h).json()["data"]
    assert t["dispatchesTodayByStatus"]["ASSIGNED"] >= 0 and set(t["dispatchesTodayByStatus"]) >= {"ASSIGNED", "COMPLETED"}
    s = cl.get(f"{B}/dashboard/safety-events?from={iso(_utc() - dt.timedelta(hours=6))}&to={iso(_utc() + dt.timedelta(hours=1))}",
               headers=h).json()["data"]
    assert s["total"] == 3 and s["open"] == 1 and s["bySeverity"]["1"] == 2 and len(s["latestOpen"]) == 1
    dh = cl.get(f"{B}/dashboard/device-health", headers=h).json()["data"]
    assert dh["lowBattery"] == 1 and dh["online"] == 1
    tr = cl.get(f"{B}/dashboard/trends?from={iso(_utc() - dt.timedelta(days=2))}&to={iso(_utc() + dt.timedelta(days=1))}",
                headers=h).json()["data"]
    assert len(tr) >= 3 and sum(d["alarms"] for d in tr) == 4 and sum(float(d["distanceKm"]) for d in tr) == 200
    o = cl.get(f"{B}/dashboard/overview", headers=h).json()["data"]
    assert o["vehicles"]["total"] == 2 and o["operations"]["activeDrivers"] == 2 and o["operations"]["licencesExpiring30Days"] == 1
    fh = cl.get(f"{B}/dashboard/fleet-health", headers=h).json()["data"]
    assert fh["deviceCount"] == 2 and fh["counts"]["LOW_BATTERY"] == 1 and fh["counts"]["NEVER_ONLINE"] == 1
    assert fh["healthyCount"] == 0
    sm = cl.get(f"{B}/devices/1/summary", headers=h).json()["data"]
    assert sm["status"] == "DRIVING" and sm["vehicle"]["terminalNo"] == "863000000001" and sm["state"]["batteryPct"] == 15
    assert sm["currentDriver"]["driverName"] == "Ravi" and sm["openAlerts"] == 2 and len(sm["recentAlerts"]) == 4
    assert sm["currentDispatch"] is None or sm["currentDispatch"]["title"] == "Morning Run"
    assert cl.get(f"{B}/devices/99/summary", headers=h).status_code == 404


def test_mobile(with_devices):
    cl, h = prepare(with_devices)
    M = f"{B}/mobile"
    s = cl.get(f"{M}/alerts/severity-summary?preview=2", headers=h).json()["data"]
    assert s["totalAlerts"] == 4 and s["totalAiEvents"] == 2 and s["totalAlarms"] == 2 and s["totalOpen"] == 2   # mobile lists every alarm, incl. passenger mismatch
    high = s["severities"][0]
    assert high["severity"] == "HIGH" and high["alerts"] == 2 and len(high["latest"]) == 2 and high["latest"][0]["category"] == "AI_EVENT"
    assert cl.get(f"{M}/alerts?severity=HIGH", headers=h).json()["total"] == 2
    assert cl.get(f"{M}/alerts?severity=bogus", headers=h).status_code == 400
    assert cl.get(f"{M}/ai-events", headers=h).json()["total"] == 2
    assert cl.get(f"{M}/alarms", headers=h).json()["total"] == 2
    assert cl.get(f"{M}/alerts?openOnly=true&category=ALL", headers=h).json()["total"] == 2
    ts = cl.get(f"{M}/trips/summary", headers=h).json()["data"]
    assert [x["stage"] for x in ts["stages"]] == ["CURRENT", "UPCOMING", "COMPLETED"] and ts["stages"][1]["count"] == 1
    assert cl.get(f"{M}/trips?stage=upcoming", headers=h).json()["data"][0]["title"] == "Morning Run"
    assert cl.get(f"{M}/trips?stage=x", headers=h).status_code == 400
    home = cl.get(f"{M}/home", headers=h).json()["data"]
    assert home["alerts"]["totalAlerts"] == 4 and home["trips"]["stages"][1]["count"] == 1


def test_search_and_assistant(with_devices):
    cl, h = prepare(with_devices)
    r = cl.get(f"{B}/search?q=bus", headers=h).json()
    assert r["data"]["vehicles"][0]["title"] == "bus-1" and r["total"] >= 1
    assert cl.get(f"{B}/search?q=ravi", headers=h).json()["data"]["drivers"][0]["title"] == "Ravi"
    assert cl.get(f"{B}/search?q=drowsy", headers=h).json()["data"]["alerts"][0]["title"] == "Drowsy"
    assert cl.get(f"{B}/search?q=depot", headers=h).json()["data"]["geofences"][0]["title"] == "Depot Alpha"
    assert cl.get(f"{B}/search?q=admin@acme", headers=h).json()["data"]["users"]
    assert cl.get(f"{B}/search?q=b", headers=h).status_code == 400
    assert cl.get(f"{B}/search?q=50%25", headers=h).json()["data"]["vehicles"] == []      # % is literal, not a wildcard
    assert len(cl.get(f"{B}/assistant/prompts", headers=h).json()["data"]) == 8
    def ask(q):
        return cl.post(f"{B}/assistant/ask", json={"question": q}, headers=h).json()["data"]
    a = ask("How many vehicles are online right now?")
    assert a["intent"] == "FLEET_STATUS" and a["answer"].startswith("1 of 2 vehicles are online") and a["simulated"] is True
    assert ask("whose licence expires soon")["intent"] == "LICENCE_EXPIRY" and "Ravi" in ask("licence")["answer"]
    assert ask("Which drivers are riskiest?")["answer"].startswith("Lowest safety scores")
    assert ask("any open alerts today")["intent"] == "OPEN_ALERTS"
    assert ask("who is on leave")["intent"] == "DRIVER_AVAILABILITY" and "2 active drivers" in ask("who is on leave")["answer"]
    assert ask("battery levels")["intent"] == "DEVICE_HEALTH"
    assert ask("give me a summary")["intent"] == "OVERVIEW"
    assert ask("tell me a joke")["intent"] == "HELP" and len(ask("zzz")["suggestions"]) == 3
    assert cl.post(f"{B}/assistant/ask", json={"question": ""}, headers=h).status_code == 400
