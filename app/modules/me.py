from __future__ import annotations

import datetime as dt
import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from .. import db
from ..common import audit, envelope, times
from ..common.errors import ApiException, ErrorCode
from ..security import passwords
from ..security.deps import current_user
from ..security.principal import AuthPrincipal
from . import auth as auth_mod, screens

router = APIRouter(prefix="/api/v1/me", tags=["me"])
EXPIRY_DAYS = {0, 3, 7, 30}


def _self(conn, me: AuthPrincipal) -> dict:
    u = db.one(conn, auth_mod._USER_SQL + "AND u.id = :id", id=me.user_id)
    if not u:
        raise ApiException(ErrorCode.UNAUTHENTICATED)
    return u


def _tenant(conn, me: AuthPrincipal):
    if me.is_platform:
        return None
    t = db.one(conn, "SELECT id, code, name FROM dbo.tenants WHERE id = :id", id=me.home_tenant_id)
    if not t:
        raise ApiException(ErrorCode.UNAUTHENTICATED)
    return t


@router.get("")
def get_me(me: AuthPrincipal = Depends(current_user)):
    with db.read_only() as conn:
        return envelope.ok(auth_mod.current_user_dto(_self(conn, me), _tenant(conn, me), me.permissions))


class UpdateMe(BaseModel):
    displayName: str | None = Field(None, max_length=150)
    email: str | None = Field(None, max_length=320)
    phone: str | None = Field(None, max_length=30)
    locale: str | None = Field(None, max_length=10)
    timezone: str | None = Field(None, max_length=50)


def _blank_to_none(v: str | None) -> str | None:
    return v.strip() if v and v.strip() else None


@router.patch("")
def update_me(body: UpdateMe, me: AuthPrincipal = Depends(current_user)):
    with db.transaction() as conn:
        u = _self(conn, me)
        if body.displayName is not None:
            u["display_name"] = body.displayName.strip()
        if body.email is not None:
            u["email"] = _blank_to_none(body.email)
        if body.phone is not None:
            u["phone"] = _blank_to_none(body.phone)
        if not u["email"] and not u["phone"]:
            raise ApiException(ErrorCode.CONTACT_REQUIRED)
        if body.locale is not None:
            u["locale"] = body.locale
        if body.timezone is not None:
            try:
                ZoneInfo(body.timezone)
            except (ZoneInfoNotFoundError, ValueError):
                raise ApiException(ErrorCode.INVALID_VALUE, "Unknown time zone")
            u["timezone"] = body.timezone
        db.execute(conn, "UPDATE dbo.users SET display_name = :d, email = :e, phone = :p, locale = :l, timezone = :z, "
                         "updated_at = :now WHERE id = :id", d=u["display_name"], e=u["email"], p=u["phone"],
                   l=u["locale"], z=u["timezone"], now=times.to_db(times.now()), id=me.user_id)
        return envelope.ok(auth_mod.current_user_dto(u, _tenant(conn, me), me.permissions))


class ChangePassword(BaseModel):
    currentPassword: str = Field(min_length=1)
    newPassword: str = Field(min_length=1)


@router.post("/password")
def change_password(body: ChangePassword, me: AuthPrincipal = Depends(current_user)):
    with db.transaction() as conn:
        u = _self(conn, me)
        if not passwords.matches(body.currentPassword, u["password_hash"]):
            raise ApiException(ErrorCode.CURRENT_PASSWORD_INCORRECT)
        passwords.check_policy(body.newPassword, u["email"], u["phone"])
        db.execute(conn, "UPDATE dbo.users SET password_hash = :h, updated_at = :now WHERE id = :id",
                   h=passwords.hash_password(body.newPassword), now=times.to_db(times.now()), id=me.user_id)
        auth_mod.revoke_all(conn, me.user_id)
        audit.record(conn, me.home_tenant_id, me.user_id, "PASSWORD_CHANGE", "USER", me.user_id)
    return envelope.ok(None)


@router.get("/menus")
def my_menus(me: AuthPrincipal = Depends(current_user)):
    with db.read_only() as conn:
        return envelope.listing(screens.menus_for_user(conn, me.permissions))


@router.get("/permissions")
def my_permissions(me: AuthPrincipal = Depends(current_user)):
    with db.read_only() as conn:
        return envelope.ok(screens.my_permissions(conn, me))


# ---- preferences -----------------------------------------------------------------------------------------------
class Preferences(BaseModel):
    theme: str = Field(pattern=r"^[a-z0-9_]{1,30}$")
    nightModeEnabled: bool = False
    nightModeFrom: dt.time | None = None
    nightModeTo: dt.time | None = None
    mapClusterEnabled: bool = True
    homeModules: list[str] = Field(max_length=20)
    deviceInfoFields: list[str] = Field(max_length=30)
    videoLayout: str = Field(pattern=r"^(GRID_1|GRID_4|GRID_9|GRID_16)$")
    videoAutoStopMin: int | None = Field(None, ge=1, le=120)
    trackAlarmTypeIds: list[int] = Field(max_length=200)
    alarmPopupCloseSec: int = Field(ge=0, le=600)
    alarmPopupMax: int = Field(ge=1, le=50)
    expiryReminderDays: int
    expiryReminderMode: str = Field(pattern=r"^(NONE|BADGE|POPUP_AND_BADGE)$")


_DEFAULT_PREFS = {"theme": "sky_blue", "nightModeEnabled": False, "nightModeFrom": None, "nightModeTo": None,
                  "mapClusterEnabled": True, "homeModules": [], "deviceInfoFields": [], "videoLayout": "GRID_4",
                  "videoAutoStopMin": None, "trackAlarmTypeIds": [], "alarmPopupCloseSec": 30, "alarmPopupMax": 10,
                  "expiryReminderDays": 7, "expiryReminderMode": "POPUP_AND_BADGE", "updatedAt": None}


def _jlist(v) -> list:
    try:
        return json.loads(v) if v else []
    except ValueError:
        return []


def _t(v):
    if v is None or isinstance(v, dt.time):
        return v
    return dt.time.fromisoformat(str(v))


def _prefs_dto(r: dict) -> dict:
    return {"theme": r["theme"], "nightModeEnabled": bool(r["night_mode_enabled"]),
            "nightModeFrom": _t(r["night_mode_from"]), "nightModeTo": _t(r["night_mode_to"]),
            "mapClusterEnabled": bool(r["map_cluster_enabled"]), "homeModules": _jlist(r["home_modules"]),
            "deviceInfoFields": _jlist(r["device_info_fields"]), "videoLayout": r["video_layout"],
            "videoAutoStopMin": r["video_auto_stop_min"], "trackAlarmTypeIds": _jlist(r["track_alarm_type_ids"]),
            "alarmPopupCloseSec": r["alarm_popup_close_sec"], "alarmPopupMax": r["alarm_popup_max"],
            "expiryReminderDays": r["expiry_reminder_days"], "expiryReminderMode": r["expiry_reminder_mode"],
            "updatedAt": r["updated_at"]}


@router.get("/preferences")
def get_preferences(me: AuthPrincipal = Depends(current_user)):
    with db.read_only() as conn:
        r = db.one(conn, "SELECT * FROM dbo.user_preferences WHERE user_id = :u", u=me.user_id)
    return envelope.ok(_prefs_dto(r) if r else dict(_DEFAULT_PREFS))


@router.put("/preferences")
def save_preferences(body: Preferences, me: AuthPrincipal = Depends(current_user)):
    if body.expiryReminderDays not in EXPIRY_DAYS:
        raise ApiException(ErrorCode.INVALID_VALUE, "expiryReminderDays must be 0, 3, 7 or 30")
    if body.nightModeEnabled and (body.nightModeFrom is None or body.nightModeTo is None):
        raise ApiException(ErrorCode.INVALID_VALUE,
                           "nightModeFrom and nightModeTo are required when night mode is enabled")
    ids = set(body.trackAlarmTypeIds)
    with db.transaction() as conn:
        if ids:
            keys = {f"i{i}": v for i, v in enumerate(ids)}
            n = db.scalar(conn, f"SELECT COUNT(*) FROM dbo.alarm_types WHERE id IN ({', '.join(':' + k for k in keys)})",
                          **keys)
            if n != len(ids):
                raise ApiException(ErrorCode.INVALID_REFERENCE, "Unknown alarm type id in trackAlarmTypeIds")
        vals = dict(theme=body.theme, nme=body.nightModeEnabled, nf=body.nightModeFrom, nt=body.nightModeTo,
                    mc=body.mapClusterEnabled, hm=json.dumps(body.homeModules), df=json.dumps(body.deviceInfoFields),
                    vl=body.videoLayout, vs=body.videoAutoStopMin, ta=json.dumps(body.trackAlarmTypeIds),
                    ac=body.alarmPopupCloseSec, am=body.alarmPopupMax, ed=body.expiryReminderDays,
                    em=body.expiryReminderMode, now=times.to_db(times.now()), u=me.user_id)
        if db.scalar(conn, "SELECT COUNT(*) FROM dbo.user_preferences WHERE user_id = :u", u=me.user_id):
            db.execute(conn, "UPDATE dbo.user_preferences SET theme=:theme, night_mode_enabled=:nme, "
                             "night_mode_from=:nf, night_mode_to=:nt, map_cluster_enabled=:mc, home_modules=:hm, "
                             "device_info_fields=:df, video_layout=:vl, video_auto_stop_min=:vs, "
                             "track_alarm_type_ids=:ta, alarm_popup_close_sec=:ac, alarm_popup_max=:am, "
                             "expiry_reminder_days=:ed, expiry_reminder_mode=:em, updated_at=:now WHERE user_id=:u",
                       **vals)
        else:
            db.execute(conn, "INSERT INTO dbo.user_preferences (tenant_id, user_id, theme, night_mode_enabled, "
                             "night_mode_from, night_mode_to, map_cluster_enabled, home_modules, device_info_fields, "
                             "video_layout, video_auto_stop_min, track_alarm_type_ids, alarm_popup_close_sec, "
                             "alarm_popup_max, expiry_reminder_days, expiry_reminder_mode, updated_at) VALUES (:t, :u, "
                             ":theme, :nme, :nf, :nt, :mc, :hm, :df, :vl, :vs, :ta, :ac, :am, :ed, :em, :now)",
                       t=me.home_tenant_id, **vals)
        r = db.one(conn, "SELECT * FROM dbo.user_preferences WHERE user_id = :u", u=me.user_id)
    return envelope.ok(_prefs_dto(r))
