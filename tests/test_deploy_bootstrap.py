"""First-deployment bootstrap: writable regulations path and idempotent first admin."""

from __future__ import annotations

from pathlib import Path

from argus.application.memory_platform import InMemoryAuditSink, InMemoryUserStore
from argus.application.usecases import ensure_admin
from argus.config import Settings


def test_t85_regulations_path_overrides_data_dir() -> None:
    """T85: regulations can live in a writable directory while policies stay in the image."""
    default = Settings(data_dir=Path("/app/data"))
    assert default.regulations_dir == Path("/app/data/regulations")
    moved = Settings(data_dir=Path("/app/data"), regulations_path=Path("/tmp/regulations"))
    assert moved.regulations_dir == Path("/tmp/regulations")
    assert moved.policies_dir == Path("/app/data/policies")


def test_t86_ensure_admin_creates_once_and_audits() -> None:
    """T86: the first admin is created only while no users exist, and the creation is audited;
    re-running the bootstrap on every deployment changes nothing."""
    users, audit = InMemoryUserStore(), InMemoryAuditSink()
    assert ensure_admin(users, audit, "admin", "hash-1", "cli:bootstrap") is True
    admin = users.get("admin")
    assert admin is not None and admin.role == "admin" and admin.password_hash == "hash-1"
    events = audit.recent(limit=10)
    assert len(events) == 1 and events[0].details["via"] == "bootstrap"

    assert ensure_admin(users, audit, "admin", "hash-2", "cli:bootstrap") is False
    assert users.get("admin").password_hash == "hash-1"  # type: ignore[union-attr]
    assert len(audit.recent(limit=10)) == 1


def test_t86_ensure_admin_skips_when_other_users_exist() -> None:
    """T86: a platform that already has users never gets an extra bootstrap admin."""
    users, audit = InMemoryUserStore(), InMemoryAuditSink()
    users.create("maria", "analyst", "hash")
    assert ensure_admin(users, audit, "admin", "hash-2", "cli:bootstrap") is False
    assert users.get("admin") is None and audit.recent(limit=10) == []
