from __future__ import annotations

import datetime as dt
from typing import Iterable

import jwt as pyjwt

from ..config import get_settings
from ..common.errors import ApiException, ErrorCode

ALG = "HS256"


def issue_access_token(user_id: int, tenant_id: int | None, role_code: str, permissions: Iterable[str],
                       now: dt.datetime) -> str:
    s = get_settings()
    claims = {"iss": s.jwt_issuer, "sub": str(user_id), "iat": int(now.timestamp()),
              "exp": int((now + s.td("access_token_ttl")).timestamp()), "role": role_code,
              "platform": tenant_id is None, "perms": sorted(set(permissions))}
    if tenant_id is not None:
        claims["tid"] = tenant_id
    return pyjwt.encode(claims, s.jwt_key, algorithm=ALG)


def decode_access_token(token: str) -> dict:
    s = get_settings()
    try:
        return pyjwt.decode(token, s.jwt_key, algorithms=[ALG], issuer=s.jwt_issuer,
                            options={"require": ["exp", "iss", "sub"]})
    except pyjwt.PyJWTError:
        raise ApiException(ErrorCode.INVALID_TOKEN)


def access_ttl_seconds() -> int:
    return int(get_settings().td("access_token_ttl").total_seconds())


def refresh_ttl_seconds() -> int:
    return int(get_settings().td("refresh_token_ttl").total_seconds())
