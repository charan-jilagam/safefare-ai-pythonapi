"""FastAPI application: the Python port of the Spring Boot fleet-bff service (context path /safe-fare)."""
from __future__ import annotations

import logging
import re
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException

from .common import audit, envelope
from .common.errors import ApiException, ErrorCode
from .config import get_settings
from .modules import alarm_rules, alarms, alerts, assets, geofences, track, trips, users, roles, menus_admin, drivers, vehicles, maintenance, commands, video, voices, workforce, dispatch, driverapp, safety, dashboard, mobile, assistant, search, platform, audit_logs, auth, me, monitor, notifications, reference, vendor_users

log = logging.getLogger("safefare")
ROUTERS = [auth.router, me.router, monitor.router, assets.router, vendor_users.router, reference.router, notifications.router, alarms.router, alerts.router, track.router, geofences.router, alarm_rules.router, trips.router, users.router, roles.router, menus_admin.router, workforce.router, dispatch.router, driverapp.router, safety.router, dashboard.router, mobile.router, assistant.router, search.router, drivers.router, vehicles.router, maintenance.router, commands.router, video.router, voices.router, platform.router, audit_logs.router]


def _details(code: ErrorCode, field_errors=None) -> dict:
    return {"errorCode": code.name, "fieldErrors": field_errors or [], "requestId": audit.request_id_var.get()}


def create_app(start_pollers: bool | None = None) -> FastAPI:
    s = get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pollers = None
        if (s.polling_enabled if start_pollers is None else start_pollers):
            from .polling.scheduler import Pollers
            pollers = Pollers()
            pollers.start()
        yield
        if pollers:
            pollers.stop()

    app = FastAPI(title="SafeFare Fleet API", version="0.1.0", lifespan=lifespan,
                  docs_url=f"{s.context_path}/docs" if s.swagger_enabled else None,
                  redoc_url=None,
                  openapi_url=f"{s.context_path}/v3/api-docs" if s.swagger_enabled else None)

    @app.middleware("http")
    async def correlation(request: Request, call_next):
        rid = request.headers.get("x-request-id")
        rid = rid if rid and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", rid) else uuid.uuid4().hex[:16]
        audit.request_id_var.set(rid)
        fwd = request.headers.get("x-forwarded-for")
        audit.client_var.set({"ip": (fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else None)),
                              "user_agent": request.headers.get("user-agent")})
        response = await call_next(request)
        response.headers["X-Request-Id"] = rid
        return response

    if s.cors_list:
        app.add_middleware(CORSMiddleware, allow_origins=s.cors_list,
                           allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
                           allow_headers=["Authorization", "Content-Type", "X-Request-Id", "Accept-Language", "X-Tenant-Id"],
                           expose_headers=["X-Request-Id"])

    @app.exception_handler(ApiException)
    async def api_exc(_: Request, e: ApiException):
        return envelope.error(e.code.status, e.message, _details(e.code, e.field_errors))

    @app.exception_handler(RequestValidationError)
    async def validation(_: Request, e: RequestValidationError):
        fields = [{"field": ".".join(str(p) for p in err["loc"] if p not in ("body", "query", "path")),
                   "message": err["msg"]} for err in e.errors()]
        return envelope.error(400, ErrorCode.VALIDATION_FAILED.default_message,
                              _details(ErrorCode.VALIDATION_FAILED, fields))

    @app.exception_handler(StarletteHTTPException)
    async def http_exc(_: Request, e: StarletteHTTPException):
        code = {404: ErrorCode.NOT_FOUND, 405: ErrorCode.METHOD_NOT_ALLOWED, 401: ErrorCode.UNAUTHENTICATED,
                403: ErrorCode.FORBIDDEN}.get(e.status_code, ErrorCode.MALFORMED_REQUEST)
        return envelope.error(code.status, code.default_message, _details(code))

    from sqlalchemy.exc import OperationalError

    @app.exception_handler(OperationalError)
    async def db_down(_: Request, e: OperationalError):
        log.error("Database unavailable: %s", str(e.orig)[:200])
        return envelope.error(503, ErrorCode.SERVICE_UNAVAILABLE.default_message,
                              _details(ErrorCode.SERVICE_UNAVAILABLE))

    @app.exception_handler(Exception)
    async def unexpected(_: Request, e: Exception):
        log.exception("Unhandled error")
        return envelope.error(500, ErrorCode.INTERNAL_ERROR.default_message, _details(ErrorCode.INTERNAL_ERROR))

    for r in ROUTERS:
        app.include_router(r, prefix=s.context_path)

    @app.get(f"{s.context_path}/actuator/health", include_in_schema=False)
    def health():
        return {"status": "UP"}

    return app


app = create_app()
