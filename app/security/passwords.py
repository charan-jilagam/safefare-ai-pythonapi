from __future__ import annotations

import bcrypt

from ..common.errors import ApiException, ErrorCode
from ..config import get_settings

MIN, MAX = 10, 72


def hash_password(raw: str) -> str:
    return bcrypt.hashpw(raw.encode(), bcrypt.gensalt(get_settings().bcrypt_strength, prefix=b"2a")).decode()


def matches(raw: str, hashed: str | None) -> bool:
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(raw.encode()[:72], hashed.encode())
    except ValueError:
        return False


def check_policy(password: str | None, email: str | None, phone: str | None) -> None:
    if (password is None or not MIN <= len(password) <= MAX
            or not any(ch.isalpha() for ch in password) or not any(ch.isdigit() for ch in password)
            or password.lower() == (email or "").lower() or password == (phone or "")):
        raise ApiException(ErrorCode.PASSWORD_POLICY)
