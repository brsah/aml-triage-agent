"""Composition root: wires settings, PostgreSQL, pgvector, tools, LLM, and the triage service
for the API, CLI, MCP server, and eval runner. The only module (with ``cli``/``api``) that
knows concrete infrastructure."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
from sqlalchemy.orm import Session, sessionmaker

from argus.agents.graph import TriageService
from argus.application.tools import Tools
from argus.config import Settings
from argus.database.repositories import (
    AlertRepository,
    AuditRepository,
    SqlTransactionSource,
    ingest_customers,
    ingest_transactions,
    load_account_view,
)
from argus.database.session import make_engine, make_session_factory, unit_of_work
from argus.database.vector_store import PgVectorStore
from argus.domain.ledger import to_ledger
from argus.domain.models import Alert
from argus.domain.ports import Embedder, LLMClient
from argus.domain.rules import generate_alerts
from argus.infrastructure.llm import OllamaClient
from argus.rag.documents import load_corpus
from argus.rag.embedders import SentenceTransformerEmbedder

SYSTEM_RULES = "system:rules"


@dataclass
class Runtime:
    """Everything a front end (API, CLI, MCP) needs."""

    settings: Settings
    tools: Tools
    llm: LLMClient
    alerts: list[Alert]
    service: TriageService

    @classmethod
    def create(
        cls, tools: Tools, llm: LLMClient, settings: Settings, alerts: list[Alert]
    ) -> Runtime:
        """Assemble a runtime from already-built parts (used by tests)."""
        return cls(settings, tools, llm, alerts, TriageService(tools, llm, settings, alerts))


def ollama_from_settings(s: Settings) -> OllamaClient:
    """OllamaClient configured from settings."""
    return OllamaClient(
        s.llm_model, s.ollama_url, s.llm_temperature, s.llm_seed, s.llm_num_ctx, s.llm_timeout_s
    )


def embedder_from_settings(s: Settings) -> SentenceTransformerEmbedder:
    """The configured sentence-transformers embedder (downloads the model on first use)."""
    return SentenceTransformerEmbedder(s.embed_model, s.embed_query_instruction)


def session_factory(s: Settings) -> sessionmaker[Session]:
    """Session factory for the configured database."""
    return make_session_factory(make_engine(s))


def ingest_frames(
    factory: sessionmaker[Session], transactions_view: pd.DataFrame, accounts: pd.DataFrame
) -> tuple[int, int]:
    """Persist customers/accounts and ledger transactions; returns (accounts, transactions)."""
    with unit_of_work(factory) as session:
        n_acc = ingest_customers(session, accounts)
        n_tx = ingest_transactions(session, to_ledger(transactions_view))
    return n_acc, n_tx


def run_rules(s: Settings, factory: sessionmaker[Session], actor: str = SYSTEM_RULES) -> list[str]:
    """Run every rule over stored transactions, persist new alerts, audit each creation."""
    with unit_of_work(factory) as session:
        alerts = generate_alerts(load_account_view(session), s)
        new_ids = AlertRepository(session).save_new(alerts)
        audit = AuditRepository(session)
        for alert_id in new_ids:
            audit.append(actor, "alert_creation", {"alert_id": alert_id})
    return new_ids


def index_documents(s: Settings, store: PgVectorStore) -> tuple[int, int]:
    """Chunk + embed regulations and internal policies into pgvector; returns (chunks, docs)."""
    chunks = load_corpus(s.regulations_dir, s.policies_dir, s.chunk_chars, s.chunk_overlap_chars)
    store.add(chunks)
    return len(chunks), len({c.doc for c in chunks})


def load_runtime(
    s: Settings, llm: LLMClient | None = None, embedder: Embedder | None = None
) -> Runtime:
    """Runtime over PostgreSQL: stored alerts, SQL transaction source, pgvector store."""
    factory = session_factory(s)
    with factory() as session:
        alerts = [a for a, _ in AlertRepository(session).list(limit=10_000)]
    store = PgVectorStore(factory, embedder or embedder_from_settings(s))
    index = store if store.count() else None
    tools = Tools(SqlTransactionSource(factory), index, s)
    return Runtime.create(tools, llm or ollama_from_settings(s), s, alerts)
