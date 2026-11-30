"""Fleet assistant (/api/v1/assistant): keyword-intent answers built from live dashboard / safety / workforce data.
Rule based (no LLM), so every answer is flagged `simulated: true` exactly as the Java service does."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from .. import db
from ..common import envelope, times
from ..security.deps import require
from ..security.principal import AuthPrincipal
from . import dashboard, drivers, safety, workforce

router = APIRouter(prefix="/api/v1/assistant", tags=["assistant"])
PROMPTS = [
    ("How many vehicles are online right now?", "FLEET_STATUS"), ("Show today's open safety alerts", "OPEN_ALERTS"),
    ("How many trips are active?", "ACTIVE_TRIPS"), ("Which drivers have the lowest safety scores?", "RISKY_DRIVERS"),
    ("Whose driving licence expires soon?", "LICENCE_EXPIRY"), ("Who is on leave or available today?", "DRIVER_AVAILABILITY"),
    ("Are any devices offline or low on battery?", "DEVICE_HEALTH"), ("Give me a fleet summary", "OVERVIEW")]
RULES = [("LICENCE_EXPIRY", ("licence", "license")),
         ("RISKY_DRIVERS", ("risky", "riskiest", "worst", "score", "dangerous", "unsafe")),
         ("DRIVER_AVAILABILITY", ("leave", "available", "availability", "absent", "roster")),
         ("ACTIVE_TRIPS", ("trip", "dispatch", "journey", "on the road")),
         ("OPEN_ALERTS", ("alert", "alarm", "event", "incident", "violation", "fatigue", "distraction", "collision")),
         ("DEVICE_HEALTH", ("health", "battery", "stale", "not reporting", "signal", "expir", "maintenance", "insurance")),
         ("FLEET_STATUS", ("online", "offline", "how many vehicle", "vehicles", "fleet status", "parked", "driving", "idle")),
         ("OVERVIEW", ("summary", "overview", "dashboard", "status"))]
LICENCE_DAYS = 30


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500, pattern=r"\S")


def classify(question: str | None) -> str:
    q = (question or "").lower()
    return next((intent for intent, words in RULES if any(w in q for w in words)), "HELP")


def _answer(question, intent, text, data):
    return {"question": question, "intent": intent, "answer": text, "data": data, "simulated": True,
            "suggestions": [t for t, i in PROMPTS if i != intent][:3]}


def _denied(question, intent, what):
    return _answer(question, intent, f"You do not have permission to view {what}.", None)


def ask(conn, me: AuthPrincipal, question: str) -> dict:
    intent, t = classify(question), me.tenant_id
    if intent == "FLEET_STATUS":
        v = dashboard.vehicles(conn, t)
        return _answer(question, intent, f"{v['online']} of {v['total']} vehicles are online ({v['driving']} driving, "
                       f"{v['idling']} idling, {v['parked']} parked); {v['offline']} offline, {v['neverOnline']} never reported "
                       f"and {v['expired']} with an expired service.", v)
    if intent == "OPEN_ALERTS":
        if not me.has("alarm.read"):
            return _denied(question, intent, "alerts")
        s = dashboard.safety_summary(conn, t, None, None)
        latest = "; ".join(f"{a['alarmName']} on {a['deviceName']}" for a in s["latestOpen"][:3])
        return _answer(question, intent, f"Today there are {s['total']} safety events, {s['open']} still open and "
                       f"{s['severe']} severe." + (f" Latest open: {latest}." if latest else ""), s)
    if intent == "ACTIVE_TRIPS":
        a = dashboard.active_trips(conn, t)
        return _answer(question, intent, f"{a['tripsInProgress']} trips are in progress ({a['dispatchesInProgress']} dispatched "
                       f"trips). {a['dispatchesToday']} dispatches are scheduled today; {a['tripsToday']} trips recorded today "
                       f"covering {a['distanceTodayKm']} km.", a)
    if intent == "RISKY_DRIVERS":
        if not (me.has("alarm.read") or me.has("driver.read")):
            return _denied(question, intent, "driver safety scores")
        rng = safety._range(None, None)
        lowest = safety._sorted_scores(safety.driver_scores_rows(conn, t, rng, None))[:3]
        text = ("There are no active drivers to score yet." if not lowest else "Lowest safety scores over the last 30 days: "
                + "; ".join(f"{s['name']} {s['score']} ({s['grade']}, {s['alarmCount']} alarms)" for s in lowest) + ".")
        return _answer(question, intent, text, lowest)
    if intent == "LICENCE_EXPIRY":
        until = times.today_utc() + dt.timedelta(days=LICENCE_DAYS)
        rows = db.rows(conn, drivers.COLUMNS + " WHERE (:t = 0 OR tenant_id = :t) AND deleted_at IS NULL "
                                               "AND licence_expires_on IS NOT NULL AND licence_expires_on <= :u "
                                               "ORDER BY licence_expires_on, name", t=t, u=until)
        dtos = [drivers.driver_dto(r, None) for r in rows]
        text = ("No driving licence expires within the next 30 days." if not dtos else
                f"{len(dtos)} licence(s) expired or expiring within 30 days: "
                + ", ".join(f"{d['name']} ({d['licence']['expiresOn']})" for d in dtos[:5]) + ".")
        return _answer(question, intent, text, dtos)
    if intent == "DRIVER_AVAILABILITY":
        if not me.has("driver.read"):
            return _denied(question, intent, "driver availability")
        a = workforce.availability_overview(conn, t, None)
        c = a["counts"]
        return _answer(question, intent, f"Of {c['TOTAL']} active drivers today: {c['AVAILABLE']} available, {c['ASSIGNED']} "
                       f"assigned, {c['ON_SHIFT']} on shift, {c['ON_TRIP']} on a trip and {c['ON_LEAVE']} on leave.", a)
    if intent == "DEVICE_HEALTH":
        h = dashboard.device_health(conn, t)
        return _answer(question, intent, f"{h['online']} devices online, {h['offline']} offline, {h['neverOnline']} never "
                       f"reported; {h['staleOver24h']} have not reported for 24 h and {h['lowBattery']} are below 20% battery. "
                       f"{h['serviceExpiring30Days']} service expiries, {h['insuranceDue30Days']} insurance and "
                       f"{h['maintenanceDue30Days']} maintenance dates fall within 30 days.", h)
    if intent == "OVERVIEW":
        o = dashboard.overview(conn, me)
        return _answer(question, intent, f"Fleet summary: {o['vehicles']['total']} vehicles ({o['vehicles']['online']} online), "
                       f"{o['trips']['tripsInProgress']} trips in progress, {o['safety']['total']} safety events today "
                       f"({o['safety']['open']} open), {o['operations']['pendingLeaveRequests']} pending leave and "
                       f"{o['operations']['pendingSwapRequests']} pending swap requests.", o)
    return _answer(question, intent, "I can answer questions about vehicle status, safety alerts, trips, driver safety scores, "
                   "licence expiry, driver availability and device health. Try one of the suggestions.", None)


@router.get("/prompts")
def prompts(me: AuthPrincipal = Depends(require("device.read"))):
    return envelope.listing([{"text": t, "intent": i} for t, i in PROMPTS])


@router.post("/ask")
def ask_ep(body: AskRequest, me: AuthPrincipal = Depends(require("device.read"))):
    with db.read_only() as c:
        return envelope.ok(ask(c, me, body.question))
