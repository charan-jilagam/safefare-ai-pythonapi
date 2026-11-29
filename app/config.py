"""Settings. Mirrors application.yml of the Java service; every value comes from the environment / .env."""
from __future__ import annotations

import base64
import re
from datetime import timedelta
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_DUR = re.compile(r"^\s*(\d+)\s*(ms|s|m|h|d)?\s*$", re.I)


def parse_duration(value: str | int | float | timedelta) -> timedelta:
    """'30s', '15m', '14d', '2h' (or a number of seconds) -> timedelta."""
    if isinstance(value, timedelta):
        return value
    if isinstance(value, (int, float)):
        return timedelta(seconds=value)
    m = _DUR.match(str(value))
    if not m:
        raise ValueError(f"bad duration: {value!r}")
    n, unit = int(m.group(1)), (m.group(2) or "s").lower()
    return {"ms": timedelta(milliseconds=n), "s": timedelta(seconds=n), "m": timedelta(minutes=n),
            "h": timedelta(hours=n), "d": timedelta(days=n)}[unit]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False,
                                      populate_by_name=True)

    # --- database ---
    db_host: str = Field("", alias="SAFEFARE_DB_HOST")
    db_port: int = Field(1433, alias="SAFEFARE_DB_PORT")
    db_name: str = Field("", alias="SAFEFARE_DB_NAME")
    db_username: str = Field("", alias="SAFEFARE_DB_USERNAME")
    db_password: str = Field("", alias="SAFEFARE_DB_PASSWORD")
    db_trust_server_cert: bool = Field(True, alias="SAFEFARE_DB_TRUST_SERVER_CERT")
    db_pool_max: int = Field(10, alias="SAFEFARE_DB_POOL_MAX")
    db_url_override: str = Field("", alias="SAFEFARE_DB_URL")  # full SQLAlchemy URL (tests / pyodbc)

    # --- server ---
    server_port: int = Field(9096, alias="SERVER_PORT")
    context_path: str = "/safe-fare"
    app_domain: str = Field("", alias="Safe_Fare_APP_DOMAIN")
    swagger_enabled: bool = Field(True, alias="FLEET_SWAGGER_ENABLED")
    api_time_zone: str = Field("Asia/Kolkata", alias="FLEET_API_TIME_ZONE")
    cors_origins: str = Field("", alias="FLEET_CORS_ORIGINS")

    # --- security ---
    jwt_secret: str = Field("", alias="FLEET_JWT_SECRET")
    jwt_issuer: str = "safefare-fleet-bff"
    access_token_ttl: str = "15m"
    refresh_token_ttl: str = "14d"
    bcrypt_strength: int = 12
    max_failed_logins: int = 5
    lock_duration: str = "15m"
    permission_cache_ttl: str = Field("30s", alias="FLEET_PERMISSION_CACHE_TTL")

    # --- vendor (GPSTrackTech / BSJ) ---
    vendor_enabled: bool = Field(True, alias="FLEET_VENDOR_ENABLED")
    vendor_api_version: str = "1.0"
    vendor_language: str = "en"
    vendor_media_base_url: str = Field("https://y.gpstracktech.com", alias="FLEET_VENDOR_MEDIA_BASE_URL")
    vendor_base_url: str = Field("https://y.gpstracktech.com/api/", alias="FLEET_VENDOR_BASE_URL")
    vendor_default_api_key: str = Field("", alias="BSJ_API_KEY")
    vendor_connect_timeout: float = 5.0
    vendor_read_timeout: float = 15.0
    vendor_time_zone: str = Field("Asia/Kolkata", alias="FLEET_VENDOR_TIME_ZONE")
    vendor_realtime_batch_size: int = 100
    vendor_max_track_range_days: int = 7
    vendor_max_query_devices: int = 100

    # --- polling ---
    polling_enabled: bool = Field(True, alias="FLEET_POLLING_ENABLED")
    polling_realtime_interval: str = Field("15s", alias="FLEET_POLLING_REALTIME_INTERVAL")
    polling_alarm_interval: str = Field("30s", alias="FLEET_POLLING_ALARM_INTERVAL")
    polling_alarm_lookback: str = Field("30m", alias="FLEET_POLLING_ALARM_LOOKBACK")
    polling_alarm_catchup: str = Field("12h", alias="FLEET_POLLING_ALARM_CATCHUP")
    polling_max_alarm_pages: int = 20
    polling_export_interval: str = Field("10s", alias="FLEET_POLLING_EXPORT_INTERVAL")
    polling_export_max_age: str = Field("24h", alias="FLEET_POLLING_EXPORT_MAX_AGE")
    polling_trip_interval: str = Field("2m", alias="FLEET_POLLING_TRIP_INTERVAL")
    polling_trip_lookback: str = Field("24h", alias="FLEET_POLLING_TRIP_LOOKBACK")

    dispatch_gps_enabled: bool = Field(False, alias="FLEET_DISPATCH_GPS_ENABLED")
    dispatch_gps_interval: str = Field("60s", alias="FLEET_DISPATCH_GPS_INTERVAL")

    # --- alert fan-out ---
    alarm_alerts_enabled: bool = Field(True, alias="FLEET_ALARM_ALERTS_ENABLED")
    alarm_alerts_roles: str = Field("ADMIN,FLEET OWNER", alias="FLEET_ALARM_ALERTS_ROLES")
    alarm_alerts_max_age: str = Field("30m", alias="FLEET_ALARM_ALERTS_MAX_AGE")

    # --- bootstrap ---
    bootstrap_enabled: bool = Field(False, alias="FLEET_BOOTSTRAP_ENABLED")
    bootstrap_tenant_code: str = Field("SAFEFARE", alias="FLEET_BOOTSTRAP_TENANT_CODE")
    bootstrap_tenant_name: str = Field("SafeFare Platform", alias="FLEET_BOOTSTRAP_TENANT_NAME")
    bootstrap_role_code: str = Field("ADMIN", alias="FLEET_BOOTSTRAP_ROLE")
    bootstrap_email: str = Field("", alias="FLEET_BOOTSTRAP_EMAIL")
    bootstrap_password: str = Field("", alias="FLEET_BOOTSTRAP_PASSWORD")

    # ---- helpers ----
    def td(self, name: str) -> timedelta:
        return parse_duration(getattr(self, name))

    @property
    def jwt_key(self) -> bytes:
        if not self.jwt_secret:
            raise RuntimeError("FLEET_JWT_SECRET is not set (base64, >= 32 bytes; openssl rand -base64 48)")
        key = base64.b64decode(self.jwt_secret)
        if len(key) < 32:
            raise RuntimeError("FLEET_JWT_SECRET must decode to at least 32 bytes")
        return key

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def database_url(self) -> str:
        if self.db_url_override:
            return self.db_url_override
        from sqlalchemy.engine import URL
        return URL.create("mssql+pymssql", username=self.db_username, password=self.db_password,
                          host=self.db_host, port=self.db_port, database=self.db_name,
                          query={"charset": "utf8"}).render_as_string(hide_password=False)


@lru_cache
def get_settings() -> Settings:
    return Settings()
