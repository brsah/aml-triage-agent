"""SQLAlchemy 2 ORM models for the Argus PostgreSQL schema (SPEC Section 3).

The Alembic migrations in ``migrations/versions`` are the authority for DDL in deployed
databases; ``tests/test_database_schema.py`` checks that these models and the migration agree.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    func,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

EMBED_DIM = 1024  # BAAI/bge-large-en-v1.5; changing it needs a new migration


NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Declarative base with a stable constraint naming convention."""

    metadata = MetaData(naming_convention=NAMING)


def _now() -> Any:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class CustomerRow(Base):
    """A bank customer. ``risk_score`` (0-100) is written by the ML scorer (Phase 5)."""

    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint("risk_score IS NULL OR risk_score BETWEEN 0 AND 100", name="risk_range"),
    )

    customer_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    risk_score: Mapped[float | None] = mapped_column(Numeric(5, 2))
    country: Mapped[str] = mapped_column(String(2))
    occupation: Mapped[str | None] = mapped_column(String(100))


class AccountRow(Base):
    """An internal account owned by a customer."""

    __tablename__ = "accounts"

    account_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.customer_id"), index=True)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TransactionRow(Base):
    """A ledger entry: ``sender_account -> receiver_account``. Either side may be external."""

    __tablename__ = "transactions"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        Index("ix_transactions_sender_ts", "sender_account", "timestamp"),
        Index("ix_transactions_receiver_ts", "receiver_account", "timestamp"),
    )

    transaction_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    sender_account: Mapped[str] = mapped_column(String(64))
    receiver_account: Mapped[str] = mapped_column(String(64))
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    currency: Mapped[str] = mapped_column(String(3))
    country: Mapped[str] = mapped_column(String(2))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    channel: Mapped[str] = mapped_column(String(20))
    memo: Mapped[str] = mapped_column(Text, default="")


class AlertRow(Base):
    """An alert raised by the rules engine (never by the LLM)."""

    __tablename__ = "alerts"
    __table_args__ = (
        CheckConstraint("severity IN ('low', 'medium', 'high')", name="severity_valid"),
        Index("ix_alerts_status_created", "status", "created_at"),
    )

    alert_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    rule_name: Mapped[str] = mapped_column(String(200))
    severity: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(32), default="open")
    created_at: Mapped[datetime] = _now()
    account_id: Mapped[str] = mapped_column(String(64), index=True)
    hits: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    priority: Mapped[Decimal] = mapped_column(Numeric(20, 2))


class InvestigationRow(Base):
    """One agent investigation of an alert (assessment, verification, metrics)."""

    __tablename__ = "investigations"
    __table_args__ = (
        CheckConstraint(
            "confidence_score IS NULL OR confidence_score BETWEEN 0 AND 1", name="confidence_range"
        ),
        Index("ix_investigations_alert_created", "alert_id", "created_at"),
    )

    investigation_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    alert_id: Mapped[str] = mapped_column(ForeignKey("alerts.alert_id"), index=True)
    status: Mapped[str] = mapped_column(String(32))
    reasoning: Mapped[str | None] = mapped_column(Text)
    recommendation: Mapped[str | None] = mapped_column(String(32))
    confidence_score: Mapped[float | None] = mapped_column(Numeric(4, 3))
    assessment: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    verification: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    started_by: Mapped[str] = mapped_column(String(200), server_default="system")
    created_at: Mapped[datetime] = _now()
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApprovalRow(Base):
    """A human action on an investigation. Only these finalize a case."""

    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint(
            "decision IN ('approve', 'reject', 'escalate', 'request_more_information')",
            name="decision_valid",
        ),
    )

    approval_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    investigation_id: Mapped[str] = mapped_column(
        ForeignKey("investigations.investigation_id"), index=True
    )
    analyst: Mapped[str] = mapped_column(String(200))
    decision: Mapped[str] = mapped_column(String(32))
    note: Mapped[str] = mapped_column(Text, default="")
    timestamp: Mapped[datetime] = _now()


class RegulationDocumentRow(Base):
    """One embedded chunk of a regulation or internal policy document."""

    __tablename__ = "regulation_documents"
    __table_args__ = (
        CheckConstraint("doc_type IN ('regulation', 'policy')", name="doc_type_valid"),
        Index(
            "ix_regulation_documents_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    document_id: Mapped[str] = mapped_column(String(32), primary_key=True)  # chunk id
    title: Mapped[str] = mapped_column(String(300))  # source document name
    source: Mapped[str] = mapped_column(String(500))
    doc_type: Mapped[str] = mapped_column(String(20), index=True)
    page: Mapped[int] = mapped_column(Integer)
    chunk_text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[Any] = mapped_column(Vector(EMBED_DIM))


class AuditLogRow(Base):
    """Append-only audit event. UPDATE and DELETE are blocked by a database trigger."""

    __tablename__ = "audit_logs"

    event_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    actor: Mapped[str] = mapped_column(String(200))
    activity: Mapped[str] = mapped_column(String(64), index=True)
    timestamp: Mapped[datetime] = _now()
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class UserRow(Base):
    """A platform user; passwords are stored only as Argon2id hashes."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'analyst', 'manager', 'auditor')", name="role_valid"),
    )

    username: Mapped[str] = mapped_column(String(100), primary_key=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=true())
    created_at: Mapped[datetime] = _now()


class SystemConfigRow(Base):
    """Runtime setting override (allow-listed keys only; every change is audited)."""

    __tablename__ = "system_config"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    updated_by: Mapped[str] = mapped_column(String(200))
    updated_at: Mapped[datetime] = _now()
