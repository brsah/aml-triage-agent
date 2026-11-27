"""Ports: the protocols the application, agent, and RAG layers depend on.

Infrastructure (LLM clients, databases, vector stores) implements these; nothing in
``argus.domain`` imports infrastructure.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Protocol

import numpy as np
import pandas as pd
from pydantic import BaseModel

from argus.domain.models import (
    Alert,
    AlertRecord,
    AuditEvent,
    Chunk,
    CustomerProfile,
    Decision,
    InvestigationRecord,
    RetrievalResult,
    TriageResult,
    UserAccount,
)

Message = dict[str, str]


class LLMResult(BaseModel):
    """Raw text plus parsed JSON (if any) and usage numbers."""

    text: str
    parsed: dict[str, Any] | None
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float


class LLMError(RuntimeError):
    """Raised when an LLM backend fails (timeout, connection, bad response)."""


class LLMClient(Protocol):
    """Anything that turns chat messages into an LLMResult."""

    model_name: str

    def generate(
        self, messages: list[Message], json_schema: dict[str, Any] | None = None
    ) -> LLMResult:
        """Generate a completion for ``messages``, optionally constrained to ``json_schema``."""
        ...


class TransactionSource(Protocol):
    """Read-only, label-free, account-centric view of transactions used by the tools.

    Rows use the account view columns (``ACCOUNT_VIEW_COLUMNS`` in ``domain.ledger``).
    """

    @property
    def as_of(self) -> datetime:
        """Timestamp of the newest transaction (the "now" for look-back windows)."""
        ...

    def account_rows(self, account_id: str) -> pd.DataFrame:
        """All transactions of one account; raises ``ToolError('not_found')`` if unknown."""
        ...

    def customer_name(self, account_id: str) -> str:
        """Customer name for an account, or ``"unknown"``."""
        ...

    def customer_profile(self, account_id: str) -> CustomerProfile | None:
        """KYC profile of the account owner, or None if not on file."""
        ...


class Embedder(Protocol):
    """Turns texts into L2-normalised float32 vectors."""

    name: str
    dim: int

    def embed(self, texts: list[str]) -> np.ndarray:
        """Embed passages; returns shape (len(texts), dim)."""
        ...

    def embed_query(self, text: str) -> np.ndarray:
        """Embed one search query; returns shape (1, dim)."""
        ...


class VectorStore(Protocol):
    """Cosine-similarity store of regulation/policy chunks."""

    def add(self, chunks: Sequence[Chunk]) -> int:
        """Embed and store chunks; returns the number stored."""
        ...

    def retrieve(
        self, query: str, k: int = 4, threshold: float = 0.3, doc_type: str | None = None
    ) -> RetrievalResult:
        """Top-``k`` chunks by cosine score; ``no_answer`` if the best score < threshold."""
        ...

    def count(self) -> int:
        """Number of stored chunks."""
        ...


class InvestigationStore(Protocol):
    """Persists investigations and human decisions (in memory, or PostgreSQL)."""

    def create(self, investigation_id: str, alert_id: str, actor: str) -> None:
        """Record that an investigation started."""
        ...

    def save_result(self, investigation_id: str, result: TriageResult) -> None:
        """Store the agent's result at the human-approval pause."""
        ...

    def save_decision(self, investigation_id: str, decision: Decision) -> None:
        """Store a human decision and update the alert/investigation status."""
        ...

    def get(self, investigation_id: str) -> InvestigationRecord | None:
        """One investigation, or None."""
        ...

    def latest_for_alert(self, alert_id: str) -> InvestigationRecord | None:
        """Most recent investigation of an alert, or None."""
        ...

    def fail(self, investigation_id: str, error: str) -> None:
        """Mark a crashed investigation failed and reopen its alert."""
        ...

    def list(self, limit: int = 100, status: str | None = None) -> list[InvestigationRecord]:
        """Newest first, optionally filtered by status."""
        ...


class AlertStore(Protocol):
    """Rule-generated alerts and their status."""

    def save_new(self, alerts: Sequence[Alert]) -> list[str]:
        """Insert alerts not seen before; return their ids."""
        ...

    def get(self, alert_id: str) -> AlertRecord | None:
        """One alert, or None."""
        ...

    def list(
        self,
        status: str | None = None,
        severity: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AlertRecord]:
        """Alerts, highest priority first."""
        ...


class AuditSink(Protocol):
    """Append-only audit trail."""

    def append(self, actor: str, activity: str, details: dict[str, Any] | None = None) -> int:
        """Record one event; returns its id."""
        ...

    def recent(
        self, limit: int = 100, activity: str | None = None, actor: str | None = None
    ) -> list[AuditEvent]:
        """Newest events first."""
        ...


class UserStore(Protocol):
    """Platform users."""

    def get(self, username: str) -> UserAccount | None:
        """User with password hash, or None."""
        ...

    def create(self, username: str, role: str, password_hash: str) -> UserAccount:
        """Create a user; raises ValueError if the username exists."""
        ...

    def list(self) -> list[UserAccount]:
        """All users (without password hashes)."""
        ...


class ConfigStore(Protocol):
    """Runtime-adjustable settings overrides (rule thresholds)."""

    def get_all(self) -> dict[str, Any]:
        """Current overrides."""
        ...

    def set(self, key: str, value: Any, actor: str) -> None:
        """Set one override."""
        ...


class LedgerStore(Protocol):
    """Transaction/customer ingestion and the account view the rules run on."""

    def ingest_transactions(self, ledger: pd.DataFrame) -> int:
        """Insert ledger rows idempotently; returns rows inserted."""
        ...

    def ingest_customers(self, accounts: pd.DataFrame) -> int:
        """Insert customers/accounts idempotently; returns accounts inserted."""
        ...

    def account_view(self) -> pd.DataFrame:
        """Account view of all transactions touching internal accounts."""
        ...

    def accounts(self) -> pd.DataFrame:
        """Internal accounts: account_id, customer_id, opened_at."""
        ...

    def set_risk_scores(self, scores: dict[str, float]) -> int:
        """Store 0-100 risk scores by customer id; returns customers updated."""
        ...


class InvestigationDispatcher(Protocol):
    """Hands an investigation to whoever runs it (in-process, or a queue worker)."""

    def dispatch(self, investigation_id: str, alert_id: str, actor: str) -> None:
        """Schedule the investigation; must not block on the LLM."""
        ...
