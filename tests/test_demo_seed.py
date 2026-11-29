"""Public demo seed: read-only demo account and idempotent selection of demo investigations."""

from __future__ import annotations

from argus.application.memory_platform import InMemoryAuditSink, InMemoryUserStore
from argus.application.usecases import demo_alerts_to_investigate, ensure_demo_user
from argus.auth.rbac import Permission, allowed
from argus.cli import build_parser


def test_t87_demo_user_is_read_only_auditor_created_once() -> None:
    """T87: the demo account is an auditor (no investigate/approve), audited, created once."""
    users, audit = InMemoryUserStore(), InMemoryAuditSink()
    assert ensure_demo_user(users, audit, "demo", "hash-1", "cli:demo-seed") is True
    demo = users.get("demo")
    assert demo is not None and demo.role == "auditor"
    assert allowed(demo.role, Permission.READ)
    assert not allowed(demo.role, Permission.INVESTIGATE)
    assert not allowed(demo.role, Permission.APPROVE)
    events = audit.recent(limit=10)
    assert len(events) == 1 and events[0].details["via"] == "demo-seed"

    assert ensure_demo_user(users, audit, "demo", "hash-2", "cli:demo-seed") is False
    assert users.get("demo").password_hash == "hash-1"  # type: ignore[union-attr]
    assert len(audit.recent(limit=10)) == 1


def test_t87_demo_user_never_changes_an_existing_account() -> None:
    """T87: if the chosen name already belongs to a real user, the seed leaves it alone."""
    users, audit = InMemoryUserStore(), InMemoryAuditSink()
    users.create("demo", "admin", "real-hash")
    assert ensure_demo_user(users, audit, "demo", "hash-2", "cli:demo-seed") is False
    account = users.get("demo")
    assert account is not None and account.role == "admin" and account.password_hash == "real-hash"
    assert audit.recent(limit=10) == []


def test_t88_demo_investigations_top_up_to_target() -> None:
    """T88: the seed investigates the top open alerts only until the target is reached."""
    open_ids = ["AL-1", "AL-2", "AL-3", "AL-4"]
    assert demo_alerts_to_investigate(open_ids, investigated=0, target=3) == [
        "AL-1",
        "AL-2",
        "AL-3",
    ]
    assert demo_alerts_to_investigate(open_ids, investigated=2, target=3) == ["AL-1"]
    assert demo_alerts_to_investigate(open_ids, investigated=3, target=3) == []
    assert demo_alerts_to_investigate(open_ids, investigated=5, target=3) == []
    assert demo_alerts_to_investigate(["AL-1"], investigated=0, target=3) == ["AL-1"]


def test_t88_demo_seed_command_is_registered() -> None:
    """T88: `argus demo-seed` exists with a configurable investigation count."""
    args = build_parser().parse_args(["demo-seed", "--investigations", "2"])
    assert args.cmd == "demo-seed" and args.investigations == 2
    assert build_parser().parse_args(["demo-seed"]).investigations == 3
