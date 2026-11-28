"""PostgreSQL implementations of the platform ports (alerts, audit, users, config, ledger)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pandas as pd
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from argus.database.orm import (
    AccountRow,
    AlertRow,
    AuditLogRow,
    CustomerRow,
    SystemConfigRow,
    UserRow,
)
from argus.database.repositories import (
    AlertRepository,
    SqlTransactionSource,
    alert_from_row,
    ingest_customers,
    ingest_transactions,
    load_account_view,
)
from argus.database.session import unit_of_work
from argus.domain.models import Alert, AlertRecord, AuditEvent, UserAccount

UNIQUE_VIOLATION = "23505"  # PostgreSQL SQLSTATE; other integrity errors (CHECK, FK) propagate


class SqlAlertStore:
    """alerts table."""

    def __init__(self, factory: sessionmaker[Session]) -> None:
        self._factory = factory

    def save_new(self, alerts: Sequence[Alert]) -> list[str]:
        """Insert unseen alerts."""
        with unit_of_work(self._factory) as s:
            return AlertRepository(s).save_new(alerts)

    @staticmethod
    def _record(row: AlertRow) -> AlertRecord:
        return AlertRecord(alert=alert_from_row(row), status=row.status, created_at=row.created_at)

    def get(self, alert_id: str) -> AlertRecord | None:
        """One alert, or None."""
        with self._factory() as s:
            row = s.get(AlertRow, alert_id)
            return self._record(row) if row else None

    def list(
        self,
        status: str | None = None,
        severity: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AlertRecord]:
        """Filtered, highest priority first."""
        stmt = select(AlertRow).order_by(AlertRow.priority.desc(), AlertRow.alert_id)
        if status is not None:
            stmt = stmt.where(AlertRow.status == status)
        if severity is not None:
            stmt = stmt.where(AlertRow.severity == severity)
        with self._factory() as s:
            return [self._record(r) for r in s.scalars(stmt.offset(offset).limit(limit))]


class SqlAuditSink:
    """audit_logs table (append-only, enforced by a trigger)."""

    def __init__(self, factory: sessionmaker[Session]) -> None:
        self._factory = factory

    def append(self, actor: str, activity: str, details: dict[str, Any] | None = None) -> int:
        """Record one event in its own transaction."""
        with unit_of_work(self._factory) as s:
            row = AuditLogRow(actor=actor, activity=activity, details=details or {})
            s.add(row)
            s.flush()
            return row.event_id

    def recent(
        self, limit: int = 100, activity: str | None = None, actor: str | None = None
    ) -> list[AuditEvent]:
        """Newest first, optionally filtered."""
        stmt = select(AuditLogRow).order_by(AuditLogRow.event_id.desc())
        if activity is not None:
            stmt = stmt.where(AuditLogRow.activity == activity)
        if actor is not None:
            stmt = stmt.where(AuditLogRow.actor == actor)
        with self._factory() as s:
            return [
                AuditEvent(
                    event_id=r.event_id,
                    actor=r.actor,
                    activity=r.activity,
                    timestamp=r.timestamp,
                    details=r.details,
                )
                for r in s.scalars(stmt.limit(limit))
            ]


class SqlUserStore:
    """users table."""

    def __init__(self, factory: sessionmaker[Session]) -> None:
        self._factory = factory

    @staticmethod
    def _user(row: UserRow) -> UserAccount:
        return UserAccount(
            username=row.username,
            role=row.role,
            is_active=row.is_active,
            password_hash=row.password_hash,
            created_at=row.created_at,
        )

    def get(self, username: str) -> UserAccount | None:
        """User with password hash, or None."""
        with self._factory() as s:
            row = s.get(UserRow, username)
            return self._user(row) if row else None

    def create(self, username: str, role: str, password_hash: str) -> UserAccount:
        """Create a user; duplicate usernames raise ValueError."""
        try:
            with unit_of_work(self._factory) as s:
                row = UserRow(username=username, role=role, password_hash=password_hash)
                s.add(row)
                s.flush()
                s.refresh(row)
                return self._user(row)
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) != UNIQUE_VIOLATION:
                raise
            raise ValueError(f"user {username!r} exists") from exc

    def list(self) -> list[UserAccount]:
        """All users."""
        with self._factory() as s:
            return [self._user(r) for r in s.scalars(select(UserRow).order_by(UserRow.username))]


class SqlConfigStore:
    """system_config table."""

    def __init__(self, factory: sessionmaker[Session]) -> None:
        self._factory = factory

    def get_all(self) -> dict[str, Any]:
        """Current overrides."""
        with self._factory() as s:
            return {r.key: r.value for r in s.scalars(select(SystemConfigRow))}

    def set(self, key: str, value: Any, actor: str) -> None:
        """Upsert one override."""
        stmt = insert(SystemConfigRow).values(key=key, value=value, updated_by=actor)
        stmt = stmt.on_conflict_do_update(
            index_elements=[SystemConfigRow.key],
            set_={"value": value, "updated_by": actor, "updated_at": datetime.now(UTC)},
        )
        with unit_of_work(self._factory) as s:
            s.execute(stmt)


class SqlLedgerStore(SqlTransactionSource):
    """Ingestion plus the read-only transaction source."""

    def ingest_transactions(self, ledger: pd.DataFrame) -> int:
        """Insert ledger rows idempotently."""
        with unit_of_work(self._factory) as s:
            return ingest_transactions(s, ledger)

    def ingest_customers(self, accounts: pd.DataFrame) -> int:
        """Insert customers/accounts idempotently."""
        with unit_of_work(self._factory) as s:
            return ingest_customers(s, accounts)

    def account_view(self) -> pd.DataFrame:
        """Account view of every transaction touching an internal account."""
        with self._factory() as s:
            return load_account_view(s)

    def accounts(self) -> pd.DataFrame:
        """Internal accounts with customer id and opening date."""
        with self._factory() as s:
            rows = s.execute(
                select(AccountRow.account_id, AccountRow.customer_id, AccountRow.opened_at)
            ).all()
        return pd.DataFrame(rows, columns=["account_id", "customer_id", "opened_at"])

    def set_risk_scores(self, scores: dict[str, float]) -> int:
        """Bulk-update ``customers.risk_score``."""
        if not scores:
            return 0
        with unit_of_work(self._factory) as s:
            s.execute(
                update(CustomerRow),
                [{"customer_id": c, "risk_score": round(v, 2)} for c, v in scores.items()],
            )
        return len(scores)
