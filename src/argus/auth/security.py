"""Password hashing (Argon2id via pwdlib) and JWT access tokens (PyJWT, HS256 by default)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from pwdlib import PasswordHash
from pydantic import BaseModel

from argus.auth.rbac import Role
from argus.config import Settings

_HASHER = PasswordHash.recommended()
MIN_PASSWORD_LENGTH = 12


class TokenClaims(BaseModel):
    """Validated access-token claims."""

    sub: str
    role: Role
    jti: str
    exp: datetime


class InvalidTokenError(Exception):
    """The bearer token is missing, malformed, expired, or for another audience."""


def hash_password(password: str) -> str:
    """Argon2id hash; refuses passwords shorter than the minimum length."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    return _HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Constant-time verification; malformed hashes count as a mismatch."""
    try:
        return _HASHER.verify(password, password_hash)
    except Exception:  # unknown/garbled hash format
        return False


# Verifying against a real hash when the user does not exist keeps login timing uniform.
DUMMY_HASH = _HASHER.hash("argus-timing-equaliser-password")


def create_access_token(username: str, role: Role, s: Settings) -> tuple[str, int]:
    """Signed JWT with sub, role, iss, aud, iat, exp, jti; returns (token, expires_in_s)."""
    now = datetime.now(UTC)
    ttl = timedelta(minutes=s.access_token_minutes)
    claims: dict[str, Any] = {
        "sub": username,
        "role": role.value,
        "iss": s.jwt_issuer,
        "aud": s.jwt_audience,
        "iat": now,
        "nbf": now,
        "exp": now + ttl,
        "jti": uuid.uuid4().hex,
    }
    token = jwt.encode(claims, s.jwt_secret.get_secret_value(), algorithm=s.jwt_algorithm)
    return token, int(ttl.total_seconds())


def decode_access_token(token: str, s: Settings) -> TokenClaims:
    """Verify signature, algorithm, issuer, audience, and expiry."""
    try:
        payload = jwt.decode(
            token,
            s.jwt_secret.get_secret_value(),
            algorithms=[s.jwt_algorithm],
            audience=s.jwt_audience,
            issuer=s.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "jti", "iss", "aud"]},
        )
        return TokenClaims.model_validate(payload)
    except (jwt.PyJWTError, ValueError) as exc:
        raise InvalidTokenError(str(exc)) from exc
