"""Role-based access control (SPEC Section 11).

admin: everything. analyst: investigate. manager: approve. auditor: read-only.
Every role can read alerts and investigations; only listed permissions allow writes.
"""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    """The four platform roles."""

    ADMIN = "admin"
    ANALYST = "analyst"
    MANAGER = "manager"
    AUDITOR = "auditor"


class Permission(StrEnum):
    """Fine-grained capabilities checked by API dependencies."""

    READ = "read"
    INGEST = "transactions:write"
    GENERATE_ALERTS = "alerts:generate"
    INVESTIGATE = "investigations:start"
    APPROVE = "approvals:write"
    READ_AUDIT = "audit:read"
    MANAGE_CONFIG = "config:write"
    MANAGE_USERS = "users:write"


ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.ADMIN: frozenset(Permission),
    Role.ANALYST: frozenset({Permission.READ, Permission.GENERATE_ALERTS, Permission.INVESTIGATE}),
    Role.MANAGER: frozenset({Permission.READ, Permission.APPROVE}),
    Role.AUDITOR: frozenset({Permission.READ, Permission.READ_AUDIT}),
}


def allowed(role: Role | str, permission: Permission) -> bool:
    """True when ``role`` holds ``permission``."""
    try:
        return permission in ROLE_PERMISSIONS[Role(role)]
    except ValueError:
        return False
