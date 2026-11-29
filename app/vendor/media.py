import re

from ..config import get_settings

_ABS = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://.*")


def resolve(url: str | None) -> str | None:
    """Turn vendor attachment paths (/workoss/adas/...) into browser-openable links."""
    if not url or not url.strip():
        return None
    value = url.strip()
    base = (get_settings().vendor_media_base_url or "").strip().rstrip("/")
    if not base or _ABS.match(value):
        return value
    return base + (value if value.startswith("/") else "/" + value)
