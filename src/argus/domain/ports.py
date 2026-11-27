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

from argus.domain.models import Chunk, RetrievalResult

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
