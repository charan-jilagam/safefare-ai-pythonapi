"""Static status catalog (port of reference/StatusCatalog.java; data converted mechanically)."""
from __future__ import annotations


def L(*a):
    return list(a)


def TR(frm, to, endpoint, side_effects):
    return {"from": frm, "to": to, "endpoint": endpoint, "sideEffects": side_effects}


def SS(name, field, values, terminal, transitions, notes):
    return {"name": name, "field": field, "values": values, "terminal": terminal,
            "transitions": transitions, "notes": notes}


def CV(time_zone, time_ranges, paging, data_source, errors, access):
    return {"timeZone": time_zone, "timeRanges": time_ranges, "paging": paging,
            "dataSource": data_source, "errors": errors, "access": access}


_SETS = L(
            SS("DISPATCH_STATUS", "status in /api/v1/dispatches responses",
                    L("ASSIGNED", "ACCEPTED", "DECLINED", "IN_PROGRESS", "COMPLETED", "CANCELLED"),
                    L("COMPLETED", "CANCELLED"),
                    L(
                            TR(L(), "ASSIGNED", "POST /api/v1/dispatches",
                                    "Rejected (409) when a BLOCKING check fails (POST /api/v1/dispatches/check). Driver notified."),
                            TR(L("ASSIGNED", "ACCEPTED", "DECLINED"), "(unchanged)", "PUT /api/v1/dispatches/{id}",
                                    "Edit. Changing the driver cancels pending swap requests and notifies both drivers."),
                            TR(L("ASSIGNED"), "ACCEPTED", "POST /api/v1/driver/dispatches/{id}/accept",
                                    "Sets respondedAt."),
                            TR(L("ASSIGNED", "ACCEPTED"), "DECLINED", "POST /api/v1/driver/dispatches/{id}/decline",
                                    "Sets respondedAt and declineReason."),
                            TR(L("ACCEPTED"), "IN_PROGRESS", "POST /api/v1/driver/dispatches/{id}/start",
                                    "Sets startedAt."),
                            TR(L("IN_PROGRESS"), "COMPLETED", "POST /api/v1/driver/dispatches/{id}/complete",
                                    "Sets completedAt."),
                            TR(L("ASSIGNED", "ACCEPTED", "DECLINED"), "CANCELLED",
                                    "POST /api/v1/dispatches/{id}/cancel",
                                    "Cancels the dispatch's PENDING swap requests and notifies the driver. Irreversible.")),
                    "Open (counts as busy for conflict checks): ASSIGNED, ACCEPTED, IN_PROGRESS."),
            SS("SWAP_STATUS", "status in /api/v1/swap-requests responses", L("PENDING", "APPROVED", "REJECTED", "CANCELLED"),
                    L("APPROVED", "REJECTED", "CANCELLED"),
                    L(
                            TR(L(), "PENDING", "POST /api/v1/dispatches/{id}/swap-requests (or the driver-app equivalent)",
                                    "Only for dispatches in ASSIGNED, ACCEPTED or DECLINED; one pending request per dispatch (409 otherwise)."),
                            TR(L("PENDING"), "APPROVED", "POST /api/v1/swap-requests/{id}/approve",
                                    "Reassigns the dispatch to the new driver (must pass BLOCKING checks). Old and new driver and the requester are notified."),
                            TR(L("PENDING"), "REJECTED", "POST /api/v1/swap-requests/{id}/reject",
                                    "Requester notified."),
                            TR(L("PENDING"), "CANCELLED", "(automatic)",
                                    "When the dispatch is cancelled or its driver is changed by an edit.")),
                    None),
            SS("LEAVE_STATUS", "LeaveDto.status", L("PENDING", "APPROVED", "REJECTED", "CANCELLED"),
                    L("REJECTED", "CANCELLED"),
                    L(
                            TR(L(), "PENDING", "POST /api/v1/leave-requests or POST /api/v1/driver/leave-requests", None),
                            TR(L("PENDING"), "APPROVED", "POST /api/v1/leave-requests/{id}/approve",
                                    "Driver notified. Dispatches on those days are NOT changed: they are listed in affectedDispatchIds for manual reassignment."),
                            TR(L("PENDING"), "REJECTED", "POST /api/v1/leave-requests/{id}/reject", "Driver notified."),
                            TR(L("PENDING", "APPROVED"), "CANCELLED", "POST /api/v1/driver/leave-requests/{id}/cancel",
                                    "Driver only. Approved leave can be cancelled only before its start date. The approver is notified.")),
                    "leaveType: CASUAL, SICK, ANNUAL, UNPAID, OTHER. Dates are inclusive UTC dates."),
            SS("DRIVER_STATUS", "DriverDto.status", L("ACTIVE", "INACTIVE"), L(),
                    L(TR(L("ACTIVE", "INACTIVE"), "ACTIVE|INACTIVE", "PUT /api/v1/drivers/{id}",
                            "INACTIVE drivers cannot be assigned, dispatched or start shifts.")),
                    None),
            SS("DRIVER_AVAILABILITY", "AvailabilityDto.status",
                    L("AVAILABLE", "ASSIGNED", "ON_SHIFT", "ON_TRIP", "ON_LEAVE"), L(), L(),
                    "Derived for a day, read-only. Precedence: ON_LEAVE > ON_TRIP > ON_SHIFT > ASSIGNED > AVAILABLE."),
            SS("ASSIGNMENT", "AssignmentDto (assignedFrom / assignedTo)", L("OPEN", "ENDED"), L("ENDED"),
                    L(
                            TR(L(), "OPEN", "POST /api/v1/drivers/{id}/assignments",
                                    "Overlapping assignments are rejected (409) unless replaceCurrent=true, which ends them at the new start."),
                            TR(L("OPEN"), "ENDED", "POST /api/v1/drivers/{id}/assignments/{assignmentId}/end",
                                    "Sets assignedTo (default now). Dispatches and shifts are not changed.")),
                    "Not a stored field: open means assignedTo is None or in the future."),
            SS("SHIFT", "ShiftDto.open", L("OPEN", "ENDED"), L("ENDED"),
                    L(
                            TR(L(), "OPEN", "POST /api/v1/driver/shifts/start",
                                    "One open shift per driver (409 otherwise). Vehicle defaults to the current assignment."),
                            TR(L("OPEN"), "ENDED", "POST /api/v1/driver/shifts/end",
                                    "Sets endedAt. Open dispatches are not changed. odometerKm may not be below the start reading.")),
                    None),
            SS("ALERT_HANDLING_STATUS", "AlertRow.handlingStatus (handlingOutcome = resolve outcome)",
                    L("NEW", "ACKNOWLEDGED", "IN_PROGRESS", "RESOLVED", "DISMISSED"), L(),
                    L(
                            TR(L("NEW"), "ACKNOWLEDGED", "POST /api/v1/alerts/{id}/acknowledge", None),
                            TR(L("NEW", "ACKNOWLEDGED", "IN_PROGRESS"), "IN_PROGRESS",
                                    "POST /api/v1/alerts/{id}/assign", "Assignee must be an ACTIVE user of the tenant."),
                            TR(L("NEW", "ACKNOWLEDGED", "IN_PROGRESS"), "RESOLVED",
                                    "POST /api/v1/alerts/{id}/resolve",
                                    "outcome required: CONFIRMED_ALARM, FALSE_POSITIVE, TEST, DISPATCH_EMERGENCY, DISPATCH_TERMINAL, VOICE_COMMAND."),
                            TR(L("NEW", "ACKNOWLEDGED", "IN_PROGRESS"), "DISMISSED",
                                    "POST /api/v1/alerts/{id}/dismiss", "Outcome FALSE_POSITIVE."),
                            TR(L("RESOLVED", "DISMISSED"), "ACKNOWLEDGED", "POST /api/v1/alerts/{id}/reopen", None)),
                    "Open: NEW, ACKNOWLEDGED, IN_PROGRESS. Every change is recorded as an action (GET /api/v1/alerts/{id}/actions)."),
            SS("NOTIFICATION_TYPE", "NotificationDto.type",
                    L("ALARM", "AI_EVENT", "GEOFENCE", "DISPATCH", "LEAVE", "SWAP", "SHIFT", "EXPIRY", "MAINTENANCE", "COMMAND", "SENSOR", "SYSTEM"),
                    L(), L(),
                    "Currently produced: ALARM, AI_EVENT, SENSOR, GEOFENCE, DISPATCH, LEAVE, SWAP, SHIFT. Treat unknown values as SYSTEM. severity 1 (severe), 2 (moderate), 3 (general), 4 (notice)."),
            SS("COMMAND_STATUS", "CommandDto.status", L("PENDING", "SENT", "PARTIAL", "SUCCESS", "FAILED"),
                    L("SUCCESS", "FAILED"), L(),
                    "Target status (CommandDto.targets[].status): QUEUED, SENT, SUCCESS, FAILED, TIMEOUT (no result after 30 min). "
                            + "Refresh with GET /api/v1/commands/{id}?refresh=true."),
            SS("VIDEO_EXPORT_STATUS", "ExportDto.status",
                    L("REQUESTED", "UPLOADING", "READY", "COPYING", "STORED", "FAILED", "EXPIRED"),
                    L("STORED", "FAILED", "EXPIRED"), L(), "Poll GET /api/v1/video/exports/{id} until READY or FAILED."),
            SS("GEOFENCE_EVENT_TYPE", "GeofenceEventDto.eventType",
                    L("ENTER", "EXIT", "OVERSPEED", "OFFSET", "INCOMPLETE"), L(), L(), None),
            SS("MAINTENANCE_REMINDER_STATUS", "ReminderDto.status", L("OPEN", "NOTIFIED", "DONE", "CANCELLED"),
                    L("DONE", "CANCELLED"),
                    L(
                            TR(L(), "OPEN", "POST /api/v1/maintenance-reminders", None),
                            TR(L("OPEN", "NOTIFIED"), "OPEN", "PUT /api/v1/maintenance-reminders/{id}",
                                    "Edit resets to OPEN so the new due point is notified again."),
                            TR(L("OPEN", "NOTIFIED"), "DONE", "POST /api/v1/maintenance-reminders/{id}/complete",
                                    "Sets completedAt."),
                            TR(L("OPEN", "NOTIFIED"), "CANCELLED", "POST /api/v1/maintenance-reminders/{id}/cancel", None)),
                    "reminderType: INSURANCE, SERVICE, MILEAGE, SERVICE_EXPIRY. NOTIFIED is set by the reminder job (not active yet)."),
            SS("ALARM_RULE_HANDLING_MODE", "AlarmRuleDto.handlingMode",
                    L("HIDE", "DISPLAY_ONLY", "PROCESS", "HIGH_PRIORITY"), L(), L(),
                    "processMode (AUTO, MANUAL) only with PROCESS; autoOutcome only with AUTO. HIGH_PRIORITY alarms are closed "
                            + "through the 5-step flow (POST /api/v1/alerts/{id}/high-priority-steps). Rules are stored; "
                            + "applying them needs alarm ingestion (not active yet)."),
            SS("HIGH_PRIORITY_STEP", "StepsDto.steps[].stepNo", L("1", "2", "3", "4", "5"), L("5"),
                    L(TR(L("previous step"), "next step", "POST /api/v1/alerts/{id}/high-priority-steps",
                            "Steps in order only. Step 1 acknowledges a NEW alert; step 5 needs outcome and resolves the alert.")),
                    "Labels: GET /api/v1/alerts/{id}/high-priority-steps."),
            SS("REPORT_JOB_STATUS", "report_jobs.status", L("QUEUED", "RUNNING", "DONE", "FAILED"),
                    L("DONE", "FAILED"), L(),
                    "report types: PARKING, DRIVING, MILEAGE, MEDIA, ALARMS, TRIPS, IDLE; formats: CSV, XLSX, PDF."))

_CONVENTIONS = CV(
            "All instants are ISO-8601 UTC (e.g. 2026-10-29T08:00:00Z); send them with Z or an offset. "
                    + "Plain dates (leave, licence) and per-day buckets are UTC dates.",
            "from is inclusive, to is exclusive: [from, to). A missing to means now; a missing from uses the endpoint's "
                    + "default span. Each endpoint documents its maximum span (400 INVALID_VALUE when exceeded or when from >= to).",
            "pageNumber starts at 1, pageSize 1-100 (default 20). total is the number of matching records across all pages; "
                    + "data holds the requested page only.",
            "Vendor-backed reads carry DataSourceInfo in extend. When the vendor returns nothing, msg and extend.message "
                    + "are \"No data from vendor\"; when stored data is served instead, extend.source is LOCAL and stale is true.",
            "Errors use the same envelope: code = HTTP status, msg = readable text, extend = {errorCode, fieldErrors[], requestId}. "
                    + "requestId equals the X-Request-Id response header.",
            "Every record is scoped to the caller's tenant (from the token). Endpoints list their required permission; "
                    + "/api/v1/driver/** additionally requires driver.app and a user linked to a driver profile and returns only that driver's data.")


def catalog() -> dict:
    return {"statusSets": _SETS, "conventions": _CONVENTIONS}
