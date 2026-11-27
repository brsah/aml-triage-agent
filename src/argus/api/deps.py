"""FastAPI dependencies: platform access, JWT authentication, RBAC, client identity."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer

from argus.api.platform import Platform
from argus.auth.rbac import Permission, Role, allowed
from argus.auth.security import InvalidTokenError, decode_access_token
from argus.domain.models import UserAccount

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/token")
UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="invalid or expired credentials",
    headers={"WWW-Authenticate": "Bearer"},
)


def get_platform(request: Request) -> Platform:
    """The platform attached at app creation."""
    platform: Platform = request.app.state.platform
    return platform


PlatformDep = Annotated[Platform, Depends(get_platform)]


def current_user(
    token: Annotated[str, Depends(oauth2_scheme)], platform: PlatformDep
) -> UserAccount:
    """Verify the bearer token and re-check the user (deactivation/role change applies now)."""
    try:
        claims = decode_access_token(token, platform.settings)
    except InvalidTokenError as exc:
        raise UNAUTHORIZED from exc
    user = platform.users.get(claims.sub)
    if user is None or not user.is_active or Role(user.role) != claims.role:
        raise UNAUTHORIZED
    return user


UserDep = Annotated[UserAccount, Depends(current_user)]


def require(permission: Permission) -> object:
    """Dependency that allows only roles holding ``permission``."""

    def check(user: UserDep) -> UserAccount:
        if not allowed(user.role, permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"role {user.role!r} lacks permission {permission.value!r}",
            )
        return user

    return Depends(check)


def client_ip(request: Request, trust_forwarded_for: bool) -> str:
    """Client address; X-Forwarded-For only when behind a trusted proxy."""
    if trust_forwarded_for and (fwd := request.headers.get("x-forwarded-for")):
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"
