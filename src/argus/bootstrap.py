"""Composition root: wires settings, PostgreSQL, pgvector, tools, LLM, checkpointer, and the
investigation service for the API, worker, CLI, MCP server, and eval runner. The only module
(with ``cli``/``api``/``worker``) that knows concrete infrastructure."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pandas as pd
from sqlalchemy.orm import Session, sessionmaker

from argus.agents.graph import TriageService
from argus.application.tools import Tools
from argus.config import Settings
from argus.database.investigation_store import SqlInvestigationStore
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
from argus.domain.ports import Embedder, InvestigationStore, LLMClient
from argus.domain.rules import generate_alerts
from argus.infrastructure.llm import OllamaClient
from argus.rag.documents import load_corpus

SYSTEM_RULES = "system:rules"


@dataclass
class Runtime:
    """Everything a front end (API, worker, CLI, MCP) needs."""

    settings: Settings
    tools: Tools
    llm: LLMClient
    alerts: list[Alert]
    service: TriageService
    session_factory: sessionmaker[Session] | None = None
    closers: list[Callable[[], None]] = field(default_factory=list)

    @classmethod
    def create(
        cls,
        tools: Tools,
        llm: LLMClient,
        settings: Settings,
        alerts: list[Alert],
        store: InvestigationStore | None = None,
        checkpointer: Any = None,
        session_factory: sessionmaker[Session] | None = None,
        alert_lookup: Callable[[str], Alert | None] | None = None,
    ) -> Runtime:
        """Assemble a runtime from already-built parts (tests pass only the first four)."""
        service = TriageService(
            tools, llm, settings, alerts, checkpointer, store=store, alert_lookup=alert_lookup
        )
        return cls(settings, tools, llm, alerts, service, session_factory)

    def close(self) -> None:
        """Release pools opened by ``load_runtime``."""
        for close in self.closers:
            close()


def _secret(value: Any, name: str) -> str:
    if value is None:
        raise ValueError(f"ARGUS_{name.upper()} must be set for this provider")
    return str(value.get_secret_value())


def llm_from_settings(s: Settings) -> LLMClient:
    """The configured LLM client (Ollama, OpenAI, or Azure OpenAI)."""
    if s.llm_provider == "openai":
        from argus.infrastructure.openai_llm import openai_chat

        return openai_chat(
            _secret(s.openai_api_key, "openai_api_key"),
            s.openai_model,
            base_url=s.openai_base_url,
            timeout_s=s.llm_timeout_s,
            temperature=s.llm_temperature,
            seed=s.llm_seed,
        )
    if s.llm_provider == "azure_openai":
        from argus.infrastructure.openai_llm import azure_openai_chat

        if not (s.azure_openai_endpoint and s.azure_openai_deployment):
            raise ValueError("ARGUS_AZURE_OPENAI_ENDPOINT and _DEPLOYMENT must be set")
        return azure_openai_chat(
            _secret(s.azure_openai_api_key, "azure_openai_api_key"),
            s.azure_openai_endpoint,
            s.azure_openai_deployment,
            s.azure_openai_api_version,
            timeout_s=s.llm_timeout_s,
            temperature=s.llm_temperature,
            seed=s.llm_seed,
        )
    return ollama_from_settings(s)


def ollama_from_settings(s: Settings) -> OllamaClient:
    """OllamaClient configured from settings."""
    return OllamaClient(
        s.llm_model, s.ollama_url, s.llm_temperature, s.llm_seed, s.llm_num_ctx, s.llm_timeout_s
    )


def embedder_from_settings(s: Settings) -> Embedder:
    """The configured embedder (downloads the BGE model on first use)."""
    if s.embed_provider == "openai":
        from openai import OpenAI

        from argus.infrastructure.openai_llm import OpenAIEmbedder

        client = OpenAI(
            api_key=_secret(s.openai_api_key, "openai_api_key"), base_url=s.openai_base_url
        )
        return OpenAIEmbedder(client, s.openai_embed_model, s.embed_dim)
    if s.embed_provider == "azure_openai":
        from openai import AzureOpenAI

        from argus.infrastructure.openai_llm import OpenAIEmbedder

        if not (s.azure_openai_endpoint and s.azure_openai_embed_deployment):
            raise ValueError("ARGUS_AZURE_OPENAI_ENDPOINT and _EMBED_DEPLOYMENT must be set")
        client = AzureOpenAI(
            api_key=_secret(s.azure_openai_api_key, "azure_openai_api_key"),
            azure_endpoint=s.azure_openai_endpoint,
            api_version=s.azure_openai_api_version,
        )
        return OpenAIEmbedder(client, s.azure_openai_embed_deployment, s.embed_dim)
    from argus.rag.embedders import SentenceTransformerEmbedder

    return SentenceTransformerEmbedder(s.embed_model, s.embed_query_instruction)


def session_factory(s: Settings) -> sessionmaker[Session]:
    """Session factory for the configured database."""
    return make_session_factory(make_engine(s))


def libpq_url(s: Settings) -> str:
    """The database URL without the SQLAlchemy driver suffix (for psycopg/libpq)."""
    return s.database_url.get_secret_value().replace("postgresql+psycopg://", "postgresql://", 1)


def postgres_checkpointer(s: Settings, setup: bool = True) -> tuple[Any, Callable[[], None]]:
    """LangGraph PostgresSaver over a connection pool, so any API/worker replica can resume
    any investigation. Returns (saver, close)."""
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    pool: ConnectionPool[Any] = ConnectionPool(
        libpq_url(s),
        max_size=s.db_pool_size,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=True,
    )
    saver = PostgresSaver(pool)
    if setup:
        saver.setup()
    return saver, pool.close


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


def alert_lookup(factory: sessionmaker[Session]) -> Callable[[str], Alert | None]:
    """Read one alert from the database (alerts created after startup are found too)."""

    def lookup(alert_id: str) -> Alert | None:
        with factory() as session:
            found = AlertRepository(session).get(alert_id)
        return found[0] if found else None

    return lookup


def load_runtime(
    s: Settings, llm: LLMClient | None = None, embedder: Embedder | None = None
) -> Runtime:
    """Runtime over PostgreSQL: SQL tools, pgvector, Postgres checkpointer and store."""
    factory = session_factory(s)
    store = PgVectorStore(factory, embedder or embedder_from_settings(s))
    tools = Tools(SqlTransactionSource(factory), store if store.count() else None, s)
    saver, close = postgres_checkpointer(s)
    rt = Runtime.create(
        tools,
        llm or llm_from_settings(s),
        s,
        [],
        store=SqlInvestigationStore(factory),
        checkpointer=saver,
        session_factory=factory,
        alert_lookup=alert_lookup(factory),
    )
    rt.closers.append(close)
    return rt
