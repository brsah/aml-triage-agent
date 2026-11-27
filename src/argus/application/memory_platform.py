"""In-memory implementations of the platform ports (unit tests and single-process demos).

PostgreSQL implementations live in ``argus.database.platform_stores``; both satisfy the same
protocols in ``argus.domain.ports`` so the API is tested without a database.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pandas as pd

from argus.domain.errors import ToolError
from argus.domain.ledger import LEDGER_COLUMNS, to_account_view
from argus.domain.models import Alert, AlertRecord, AuditEvent, CustomerProfile, UserAccount
from argus.infrastructure.memory_store import InMemoryTransactionSource


class InMemoryAlertStore:
    """Alerts in a dict; ``set_status`` is wired to the investigation store."""

    def __init__(self, alerts: Sequence[Alert] = ()) -> None:
        self._records: dict[str, AlertRecord] = {}
        self.save_new(alerts)

    def save_new(self, alerts: Sequence[Alert]) -> list[str]:
        """Insert unseen alerts as ``open``."""
        new = [a for a in alerts if a.alert_id not in self._records]
        now = datetime.now(UTC)
        for a in new:
            self._records[a.alert_id] = AlertRecord(alert=a, status="open", created_at=now)
        return [a.alert_id for a in new]

    def get(self, alert_id: str) -> AlertRecord | None:
        """One alert, or None."""
        return self._records.get(alert_id)

    def list(
        self,
        status: str | None = None,
        severity: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AlertRecord]:
        """Filtered, highest priority first."""
        rows = [
            r
            for r in self._records.values()
            if (status is None or r.status == status)
            and (severity is None or r.alert.severity == severity)
        ]
        rows.sort(key=lambda r: (-r.alert.priority, r.alert.alert_id))
        return rows[offset : offset + limit]

    def set_status(self, alert_id: str, status: str) -> None:
        """Update one alert's status (ignored for unknown ids)."""
        if alert_id in self._records:
            rec = self._records[alert_id]
            self._records[alert_id] = rec.model_copy(update={"status": status})


class InMemoryAuditSink:
    """Append-only list; there is deliberately no update or delete method."""

    def __init__(self) -> None:
        self._events: list[AuditEvent] = []
        self._lock = threading.Lock()

    def append(self, actor: str, activity: str, details: dict[str, Any] | None = None) -> int:
        """Record one event."""
        with self._lock:
            event = AuditEvent(
                event_id=len(self._events) + 1,
                actor=actor,
                activity=activity,
                timestamp=datetime.now(UTC),
                details=dict(details or {}),
            )
            self._events.append(event)
            return event.event_id

    def recent(
        self, limit: int = 100, activity: str | None = None, actor: str | None = None
    ) -> list[AuditEvent]:
        """Newest first, optionally filtered."""
        rows = [
            e
            for e in reversed(self._events)
            if (activity is None or e.activity == activity) and (actor is None or e.actor == actor)
        ]
        return rows[:limit]


class InMemoryUserStore:
    """Users keyed by username."""

    def __init__(self) -> None:
        self._users: dict[str, UserAccount] = {}

    def get(self, username: str) -> UserAccount | None:
        """User with password hash, or None."""
        return self._users.get(username)

    def create(self, username: str, role: str, password_hash: str) -> UserAccount:
        """Create a user; duplicate usernames are refused."""
        if username in self._users:
            raise ValueError(f"user {username!r} exists")
        user = UserAccount(
            username=username,
            role=role,
            password_hash=password_hash,
            created_at=datetime.now(UTC),
        )
        self._users[username] = user
        return user

    def list(self) -> list[UserAccount]:
        """All users."""
        return sorted(self._users.values(), key=lambda u: u.username)


class InMemoryConfigStore:
    """Overrides in a dict."""

    def __init__(self) -> None:
        self._values: dict[str, Any] = {}

    def get_all(self) -> dict[str, Any]:
        """Current overrides."""
        return dict(self._values)

    def set(self, key: str, value: Any, actor: str) -> None:
        """Set one override."""
        self._values[key] = value


class InMemoryLedgerStore:
    """Ledger + customer frames that also serve as the tools' ``TransactionSource``."""

    def __init__(self, ledger: pd.DataFrame | None = None, accounts: pd.DataFrame | None = None):
        self._ledger = ledger if ledger is not None else pd.DataFrame(columns=LEDGER_COLUMNS)
        self._accounts = (
            accounts
            if accounts is not None
            else pd.DataFrame(columns=["account_id", "customer_id", "customer_name"])
        )
        self._source: InMemoryTransactionSource | None = None

    def ingest_transactions(self, ledger: pd.DataFrame) -> int:
        """Append unseen transaction ids."""
        new = ledger[~ledger["transaction_id"].isin(self._ledger["transaction_id"])]
        new = new.drop_duplicates("transaction_id")
        if not new.empty:
            frames = [f for f in (self._ledger, new[LEDGER_COLUMNS]) if not f.empty]
            self._ledger = pd.concat(frames, ignore_index=True)
            self._source = None
        return len(new)

    def ingest_customers(self, accounts: pd.DataFrame) -> int:
        """Append unseen accounts."""
        new = accounts[~accounts["account_id"].isin(self._accounts["account_id"])]
        if not new.empty:
            frames = [f for f in (self._accounts, new) if not f.empty]
            self._accounts = pd.concat(frames, ignore_index=True)
            self._source = None
        return len(new)

    def account_view(self) -> pd.DataFrame:
        """Account view over internal accounts."""
        return to_account_view(self._ledger, set(self._accounts["account_id"]))

    def accounts(self) -> pd.DataFrame:
        """Internal accounts (with whatever KYC columns were ingested)."""
        return self._accounts.copy()

    def set_risk_scores(self, scores: dict[str, float]) -> int:
        """Write scores onto the accounts frame by customer id."""
        if "customer_id" not in self._accounts:
            return 0
        mapped = self._accounts["customer_id"].map(scores)
        self._accounts = self._accounts.assign(risk_score=mapped)
        self._source = None
        return int(mapped.notna().sum())

    def _view_source(self) -> InMemoryTransactionSource:
        if self._source is None:
            if self._ledger.empty:
                raise ToolError("unavailable", "no transactions ingested")
            self._source = InMemoryTransactionSource(self.account_view(), self._accounts)
        return self._source

    @property
    def as_of(self) -> datetime:
        """Newest transaction timestamp."""
        return self._view_source().as_of

    def account_rows(self, account_id: str) -> pd.DataFrame:
        """Account-view rows for one account."""
        return self._view_source().account_rows(account_id)

    def customer_name(self, account_id: str) -> str:
        """Customer name, or ``"unknown"``."""
        return self._view_source().customer_name(account_id)

    def customer_profile(self, account_id: str) -> CustomerProfile | None:
        """KYC profile when on file."""
        return self._view_source().customer_profile(account_id)
