"""Driver mobile-app API (/api/v1/driver/...): the signed-in user's own driver profile, trips, shifts, leave, checklists.

Every call needs `own.data.read` + `driver.app` + the endpoint's own permission, and the account must be linked to a
driver (drivers.user_id). Safety events / score / alert poll are served by the safety module."""
from __future__ import annotations

import datetime as dt
from typing import Callable

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import db
from ..common import audit, envelope, paging, times
from ..common.errors import ApiException, ErrorCode
from ..common.util import blank_to_none
from ..security.deps import current_user
from ..security.principal import AuthPrincipal
from . import dispatch, drivers, workforce

router = APIRouter(prefix="/api/v1/driver", tags=["driver-app"])


def app(code: str) -> Callable[..., AuthPrincipal]:
    def dep(me: AuthPrincipal = Depends(current_user)) -> AuthPrincipal:
        if not (me.has("own.data.read") and me.has("driver.app") and me.has(code)):
            raise ApiException(ErrorCode.FORBIDDEN)
        return me
    return dep


def my_driver(conn, me: AuthPrincipal) -> dict:
    t = me.require_tenant() if me.tenant_id == 0 else me.tenant_id
    r = drivers.driver_by_user(conn, t, me.user_id)
    if not r:
        raise ApiException.forbidden("Your account is not linked to a driver profile")
    return r


def _driver_dto(conn, me, r: dict) -> dict:
    return drivers.driver_dto(r, drivers.current_of_driver(conn, me.tenant_id, r["id"], times.now()))


class ContactRequest(BaseModel):
    phone: str | None = Field(None, max_length=30)
    email: str | None = Field(None, max_length=320, pattern=r"^[^@\s]+@[^@\s]+$")
    address: str | None = Field(None, max_length=500)
    emergencyContactName: str | None = Field(None, max_length=150)
    emergencyContactPhone: str | None = Field(None, max_length=30)


def _keep(value, current):
    return current if value is None else blank_to_none(value)


@router.get("/me")
def me_profile(me: AuthPrincipal = Depends(app("driver.app.profile.read"))):
    with db.read_only() as c:
        return envelope.ok(_driver_dto(c, me, my_driver(c, me)))


@router.patch("/me")
def update_me(body: ContactRequest, me: AuthPrincipal = Depends(app("driver.app.profile.update"))):
    with db.transaction() as c:
        d = my_driver(c, me)
        db.execute(c, "UPDATE dbo.drivers SET phone = :phone, email = :email, address = :addr, "
                      "emergency_contact_name = :en, emergency_contact_phone = :ep, updated_at = :now "
                      "WHERE (:t = 0 OR tenant_id = :t) AND id = :id", t=me.tenant_id, id=d["id"],
                   phone=_keep(body.phone, d["phone"]), email=_keep(body.email, d["email"]),
                   addr=_keep(body.address, d["address"]), en=_keep(body.emergencyContactName, d["emergency_contact_name"]),
                   ep=_keep(body.emergencyContactPhone, d["emergency_contact_phone"]), now=times.to_db(times.now()))
        audit.record(c, me.tenant_id, me.user_id, "DRIVER_SELF_UPDATE", "DRIVER", d["id"], None, {"fields": "contact"})
        return envelope.ok(_driver_dto(c, me, my_driver(c, me)))


@router.get("/assignment")
def assignment(me: AuthPrincipal = Depends(app("driver.app.work.read"))):
    with db.read_only() as c:
        d = my_driver(c, me)
        day = times.utc_day_start(times.today_utc())
        today, _ = dispatch.search(c, me.tenant_id, day, day + dt.timedelta(days=1), None, d["id"], None, 1, 100)
        active, _ = dispatch.search(c, me.tenant_id, day - dt.timedelta(days=3), day + dt.timedelta(days=1),
                                    ["IN_PROGRESS"], d["id"], None, 1, 1)
        now = times.now()
        upcoming, _ = dispatch.search(c, me.tenant_id, now, now + dt.timedelta(days=30), ["ASSIGNED", "ACCEPTED"],
                                      d["id"], None, 1, 100)
        nxt = next((x for x in upcoming if times.as_utc(x["scheduled_start"]) > now), None)
        cur = drivers.assignment_dto(drivers.current_of_driver(c, me.tenant_id, d["id"], now))
        shift = workforce.open_shift(c, me.tenant_id, d["id"])
        return envelope.ok({"driver": drivers.driver_dto(d, None), "currentVehicle": cur,
                            "activeTrip": dispatch.dto(active[0]) if active else None,
                            "nextTrip": dispatch.dto(nxt) if nxt else None,
                            "today": [dispatch.dto(x) for x in today],
                            "currentShift": workforce.shift_dto(shift) if shift else None})


@router.get("/dispatches")
def my_dispatches(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
                  status: list[str] | None = Query(None), pageNumber: int = Query(1, ge=1),
                  pageSize: int = Query(20, ge=1, le=100), me: AuthPrincipal = Depends(app("driver.app.work.read"))):
    with db.read_only() as c:
        d = my_driver(c, me)
        rows, total = dispatch.search(c, me.tenant_id, frm, to, status, d["id"], None, pageNumber, pageSize)
    return envelope.page([dispatch.dto(r) for r in rows], total)


@router.get("/dispatches/{did}")
def my_dispatch(did: int, me: AuthPrincipal = Depends(app("driver.app.work.read"))):
    with db.read_only() as c:
        return envelope.ok(dispatch.dto(dispatch.own(c, me.tenant_id, my_driver(c, me)["id"], did)))


@router.post("/dispatches/{did}/accept")
def accept(did: int, me: AuthPrincipal = Depends(app("driver.app.work.respond"))):
    with db.transaction() as c:
        return envelope.ok(dispatch.dto(dispatch.accept(c, me, me.tenant_id, my_driver(c, me)["id"], did)))


@router.post("/dispatches/{did}/decline")
def decline(did: int, body: dispatch.ReasonRequest | None = None, me: AuthPrincipal = Depends(app("driver.app.work.respond"))):
    with db.transaction() as c:
        return envelope.ok(dispatch.dto(dispatch.decline(c, me, me.tenant_id, my_driver(c, me)["id"], did,
                                                         body.reason if body else None)))


@router.post("/dispatches/{did}/start")
def start(did: int, me: AuthPrincipal = Depends(app("driver.app.work.execute"))):
    with db.transaction() as c:
        return envelope.ok(dispatch.dto(dispatch.start(c, me, me.tenant_id, my_driver(c, me)["id"], did)))


@router.post("/dispatches/{did}/complete")
def complete(did: int, me: AuthPrincipal = Depends(app("driver.app.work.execute"))):
    with db.transaction() as c:
        return envelope.ok(dispatch.dto(dispatch.complete(c, me, me.tenant_id, my_driver(c, me)["id"], did)))


@router.post("/dispatches/{did}/swap-requests")
def request_swap(did: int, body: dispatch.SwapRequest, me: AuthPrincipal = Depends(app("driver.app.swap.create"))):
    with db.transaction() as c:
        dispatch.own(c, me.tenant_id, my_driver(c, me)["id"], did)
        return envelope.created(dispatch.swap_dto(dispatch.request_swap(c, me, me.tenant_id, did, body)))


@router.get("/shifts/current")
def current_shift(me: AuthPrincipal = Depends(app("driver.app.shift.read"))):
    with db.read_only() as c:
        s = workforce.open_shift(c, me.tenant_id, my_driver(c, me)["id"])
        return envelope.ok(workforce.shift_dto(s) if s else None)


@router.post("/shifts/start")
def start_shift(body: workforce.ShiftStartRequest | None = None, me: AuthPrincipal = Depends(app("driver.app.shift.start"))):
    with db.transaction() as c:
        return envelope.created(workforce.start_shift(c, me, me.tenant_id, my_driver(c, me)["id"],
                                                      body or workforce.ShiftStartRequest()))


@router.post("/shifts/end")
def end_shift(body: workforce.ShiftEndRequest | None = None, me: AuthPrincipal = Depends(app("driver.app.shift.end"))):
    with db.transaction() as c:
        return envelope.ok(workforce.end_shift(c, me, me.tenant_id, my_driver(c, me)["id"],
                                               body or workforce.ShiftEndRequest()))


@router.get("/working-hours")
def working_hours(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
                  me: AuthPrincipal = Depends(app("driver.app.shift.read"))):
    with db.read_only() as c:
        return envelope.ok(workforce.working_hours(c, me.tenant_id, my_driver(c, me)["id"], frm, to))


@router.get("/leave-requests")
def my_leave(status: str | None = None, pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
             me: AuthPrincipal = Depends(app("driver.app.leave.read"))):
    with db.read_only() as c:
        d = my_driver(c, me)
        where = " WHERE (:t = 0 OR l.tenant_id = :t) AND (:st IS NULL OR l.status = :st) AND l.driver_id = :d"
        p = {"t": me.tenant_id, "st": blank_to_none(status), "d": d["id"]}
        total = int(db.scalar(c, "SELECT COUNT(*) FROM dbo.driver_leave_requests l" + where, **p) or 0)
        rows = db.rows(c, workforce.LEAVE_SELECT + where + " " + db.page_clause(
            c.dialect.name, "l.start_date DESC, l.id DESC", paging.offset(pageNumber, pageSize), pageSize), **p)
        return envelope.page([workforce.leave_dto(c, me.tenant_id, r) for r in rows], total)


@router.post("/leave-requests")
def request_leave(body: workforce.LeaveRequest, me: AuthPrincipal = Depends(app("driver.app.leave.create"))):
    with db.transaction() as c:
        return envelope.created(workforce.request_leave(c, me, me.tenant_id, my_driver(c, me)["id"], body))


@router.post("/leave-requests/{lid}/cancel")
def cancel_leave(lid: int, me: AuthPrincipal = Depends(app("driver.app.leave.cancel"))):
    with db.transaction() as c:
        return envelope.ok(workforce.cancel_leave(c, me, me.tenant_id, my_driver(c, me)["id"], lid))


@router.get("/checklist-template")
def checklist_template(me: AuthPrincipal = Depends(app("driver.app.checklist.read"))):
    return envelope.listing([{"key": k, "label": label, "category": cat, "critical": crit}
                             for k, label, cat, crit in workforce.CHECKLIST])


@router.post("/checklists")
def submit_checklist(body: workforce.ChecklistRequest, me: AuthPrincipal = Depends(app("driver.app.checklist.submit"))):
    with db.transaction() as c:
        return envelope.created(workforce.submit_checklist(c, me, me.tenant_id, my_driver(c, me)["id"], body))


@router.get("/checklists")
def my_checklists(frm: dt.datetime | None = Query(None, alias="from"), to: dt.datetime | None = None,
                  pageNumber: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100),
                  me: AuthPrincipal = Depends(app("driver.app.checklist.read"))):
    from ..common import ranges
    rng = ranges.of(frm, to, dt.timedelta(days=7), workforce.MAX_SHIFT_RANGE)
    with db.read_only() as c:
        d = my_driver(c, me)
        where = (" WHERE (:t = 0 OR c.tenant_id = :t) AND c.driver_id = :d AND c.submitted_at >= :f AND c.submitted_at < :to")
        p = {"t": me.tenant_id, "d": d["id"], "f": times.to_db(rng.start), "to": times.to_db(rng.end)}
        total = int(db.scalar(c, "SELECT COUNT(*) FROM dbo.driver_checklists c" + where, **p) or 0)
        rows = db.rows(c, workforce.CHECK_SELECT + where + " " + db.page_clause(
            c.dialect.name, "c.submitted_at DESC, c.id DESC", paging.offset(pageNumber, pageSize), pageSize), **p)
    return envelope.page([workforce.checklist_dto(r) for r in rows], total)
