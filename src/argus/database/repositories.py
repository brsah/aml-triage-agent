"""Repositories over the PostgreSQL schema. Every statement is built with SQLAlchemy
(bound parameters only); nothing here accepts SQL text from callers or the LLM."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

import pandas as pd
from sqlalchemy import func, or_, select, update
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from argus.database.orm import AccountRow, AlertRow, AuditLogRow, CustomerRow, TransactionRow
from argus.domain.errors import ToolError
from argus.domain.ledger import LEDGER_COLUMNS, to_account_view
from argus.domain.models import Alert, CustomerProfile, RuleHit

BATCH = 5_000


def _utc(series: pd.Series) -> pd.Series:
    """Timestamps as timezone-aware UTC (naive input is taken to be UTC)."""
    ts = pd.to_datetime(series)
    return ts.dt.tz_localize("UTC") if ts.dt.tz is None else ts.dt.tz_convert("UTC")


def _naive_utc(series: pd.Series) -> pd.Series:
    """Timestamps as naive UTC, the form the rules and tools compute with."""
    ts = pd.to_datetime(series)
    return ts.dt.tz_convert("UTC").dt.tz_localize(None) if ts.dt.tz is not None else ts


def _records(df: pd.DataFrame) -> list[dict[str, Any]]:
    return [{str(k): v for k, v in r.items()} for r in df.to_dict(orient="records")]


def _insert_ignore(session: Session, model: type[Any], rows: list[dict[str, Any]]) -> int:
    """Batched ``INSERT ... ON CONFLICT DO NOTHING``; returns rows actually inserted.

    Counts ``RETURNING`` rows rather than ``rowcount``, which drivers may report as -1.
    """
    pk = sa_inspect(model).primary_key[0]
    inserted = 0
    for start in range(0, len(rows), BATCH):
        stmt = (
            insert(model).values(rows[start : start + BATCH]).on_conflict_do_nothing().returning(pk)
        )
        inserted += len(session.execute(stmt).all())
    return inserted


def ingest_customers(session: Session, accounts: pd.DataFrame) -> int:
    """Upsert customers and their accounts from a generator/onboarding frame.

    Columns: account_id, customer_id, customer_name, country, occupation, opened_at.
    """
    customers = accounts.drop_duplicates("customer_id")
    _insert_ignore(
        session,
        CustomerRow,
        [
            {
                "customer_id": r["customer_id"],
                "name": r["customer_name"],
                "country": r["country"],
                "occupation": r["occupation"],
                "risk_score": None,
            }
            for r in _records(customers)
        ],
    )
    acc = accounts.assign(opened_at=_utc(accounts["opened_at"]))
    return _insert_ignore(
        session, AccountRow, _records(acc[["account_id", "customer_id", "opened_at"]])
    )


def ingest_transactions(session: Session, ledger: pd.DataFrame) -> int:
    """Insert ledger rows idempotently (existing transaction ids are skipped)."""
    df = ledger[LEDGER_COLUMNS].assign(timestamp=_utc(ledger["timestamp"]))
    amounts = [Decimal(str(round(float(a), 2))) for a in df["amount"]]
    df["amount"] = pd.Series(amounts, index=df.index, dtype=object)
    return _insert_ignore(session, TransactionRow, _records(df))


def _ledger_frame(rows: Iterable[TransactionRow]) -> pd.DataFrame:
    df = pd.DataFrame(
        [{c: getattr(r, c) for c in LEDGER_COLUMNS} for r in rows], columns=LEDGER_COLUMNS
    )
    df["timestamp"] = _naive_utc(df["timestamp"]) if not df.empty else df["timestamp"]
    return df


def internal_accounts(session: Session) -> set[str]:
    """Ids of all internal accounts."""
    return set(session.scalars(select(AccountRow.account_id)))


def load_account_view(session: Session) -> pd.DataFrame:
    """Account view of every transaction touching an internal account (rules input)."""
    rows = session.scalars(select(TransactionRow).order_by(TransactionRow.timestamp))
    return to_account_view(_ledger_frame(rows), internal_accounts(session))


class SqlTransactionSource:
    """``TransactionSource`` backed by PostgreSQL (read-only queries)."""

    def __init__(self, factory: sessionmaker[Session]) -> None:
        self._factory = factory

    @property
    def as_of(self) -> datetime:
        """Newest transaction timestamp (naive UTC)."""
        with self._factory() as s:
            newest = s.scalar(select(func.max(TransactionRow.timestamp)))
        if newest is None:
            raise ToolError("unavailable", "no transactions ingested")
        as_of: datetime = pd.Timestamp(newest).tz_convert("UTC").tz_localize(None).to_pydatetime()
        return as_of

    def account_rows(self, account_id: str) -> pd.DataFrame:
        """All transactions of one account in the account view."""
        with self._factory() as s:
            if s.get(AccountRow, account_id) is None:
                raise ToolError("not_found", f"unknown account: {account_id}")
            stmt = select(TransactionRow).where(
                or_(
                    TransactionRow.sender_account == account_id,
                    TransactionRow.receiver_account == account_id,
                )
            )
            ledger = _ledger_frame(s.scalars(stmt))
        return to_account_view(ledger, {account_id})

    def customer_name(self, account_id: str) -> str:
        """Owning customer's name, or ``"unknown"``."""
        with self._factory() as s:
            stmt = (
                select(CustomerRow.name)
                .join(AccountRow, AccountRow.customer_id == CustomerRow.customer_id)
                .where(AccountRow.account_id == account_id)
            )
            return s.scalar(stmt) or "unknown"

    def customer_profile(self, account_id: str) -> CustomerProfile | None:
        """KYC profile joined from accounts and customers."""
        with self._factory() as s:
            stmt = (
                select(CustomerRow, AccountRow.opened_at)
                .join(AccountRow, AccountRow.customer_id == CustomerRow.customer_id)
                .where(AccountRow.account_id == account_id)
            )
            row = s.execute(stmt).first()
        if row is None:
            return None
        customer, opened = row
        return CustomerProfile(
            customer_id=customer.customer_id,
            name=customer.name,
            country=customer.country,
            occupation=customer.occupation,
            account_opened_at=pd.Timestamp(opened).tz_convert("UTC").tz_localize(None),
            risk_score=None if customer.risk_score is None else float(customer.risk_score),
        )


def alert_from_row(row: AlertRow) -> Alert:
    """Domain alert from a database row."""
    return Alert(
        alert_id=row.alert_id,
        account_id=row.account_id,
        rule_ids=row.rule_name.split("+"),
        hits=[RuleHit.model_validate(h) for h in row.hits],
        total_amount=float(row.total_amount),
        priority=float(row.priority),
        severity=row.severity,  # CHECK constraint guarantees a valid value
    )


class AlertRepository:
    """Persist and read rule-generated alerts."""

    def __init__(self, session: Session) -> None:
        self._s = session

    def save_new(self, alerts: Sequence[Alert]) -> list[str]:
        """Insert alerts not seen before (stable ids make re-runs idempotent); return new ids."""
        new = []
        for a in alerts:
            stmt = (
                insert(AlertRow)
                .values(
                    alert_id=a.alert_id,
                    rule_name="+".join(a.rule_ids),
                    severity=a.severity,
                    status="open",
                    account_id=a.account_id,
                    hits=[h.model_dump() for h in a.hits],
                    total_amount=Decimal(str(a.total_amount)),
                    priority=Decimal(str(a.priority)),
                )
                .on_conflict_do_nothing()
                .returning(AlertRow.alert_id)
            )
            new += list(self._s.scalars(stmt))
        return new

    def list(self, status: str | None = None, limit: int = 500) -> list[tuple[Alert, str]]:
        """Alerts with their status, highest priority first."""
        stmt = select(AlertRow).order_by(AlertRow.priority.desc(), AlertRow.alert_id)
        if status is not None:
            stmt = stmt.where(AlertRow.status == status)
        return [(alert_from_row(r), r.status) for r in self._s.scalars(stmt.limit(limit))]

    def get(self, alert_id: str) -> tuple[Alert, str] | None:
        """One alert with its status, or None."""
        row = self._s.get(AlertRow, alert_id)
        return (alert_from_row(row), row.status) if row else None

    def set_status(self, alert_id: str, status: str) -> None:
        """Update an alert's workflow status."""
        self._s.execute(update(AlertRow).where(AlertRow.alert_id == alert_id).values(status=status))


class AuditRepository:
    """Append-only audit trail (the database rejects UPDATE/DELETE on ``audit_logs``)."""

    def __init__(self, session: Session) -> None:
        self._s = session

    def append(self, actor: str, activity: str, details: dict[str, Any] | None = None) -> int:
        """Record one event; returns its id."""
        row = AuditLogRow(actor=actor, activity=activity, details=details or {})
        self._s.add(row)
        self._s.flush()
        return row.event_id

    def recent(
        self, limit: int = 100, activities: Collection[str] | None = None
    ) -> list[dict[str, Any]]:
        """Newest events first."""
        stmt = select(AuditLogRow).order_by(AuditLogRow.event_id.desc()).limit(limit)
        if activities:
            stmt = stmt.where(AuditLogRow.activity.in_(list(activities)))
        return [
            {
                "event_id": r.event_id,
                "actor": r.actor,
                "activity": r.activity,
                "timestamp": r.timestamp,
                "details": r.details,
            }
            for r in self._s.scalars(stmt)
        ]
