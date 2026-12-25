"""Composition root: wires settings, PostgreSQL, pgvector, tools, LLM, checkpointer, dispatcher,
and rate limiter for the API, worker, CLI, MCP server, and eval runner. The only module (with
``cli``/``api``/``worker``) that knows concrete infrastructure."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pandas as pd
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from argus.agents.graph import TriageService
from argus.api.platform import Platform
from argus.api.ratelimit import MemoryRateLimiter, RateLimiter, RedisRateLimiter
from argus.application.tools import Tools
from argus.application.usecases import InlineDispatcher, Investigator, generate_alerts_usecase
from argus.config import Settings
from argus.database.investigation_store import SqlInvestigationStore
from argus.database.platform_stores import (
    SqlAlertStore,
    SqlAuditSink,
    SqlConfigStore,
    SqlLedgerStore,
    SqlUserStore,
)
from argus.database.repositories import SqlTransactionSource
from argus.database.session import make_engine, make_session_factory
from argus.database.vector_store import PgVectorStore
from argus.domain.ledger import to_ledger
from argus.domain.models import Alert
from argus.domain.ports import Embedder, InvestigationDispatcher, LLMClient
from argus.infrastructure.llm import OllamaClient
from argus.rag.documents import load_corpus

SYSTEM_RULES = "system:rules"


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
    ledger = SqlLedgerStore(factory)
    return ledger.ingest_customers(accounts), ledger.ingest_transactions(
        to_ledger(transactions_view)
    )


def run_rules(s: Settings, factory: sessionmaker[Session], actor: str = SYSTEM_RULES) -> list[str]:
    """Run every rule over stored transactions, persist new alerts, audit each creation."""
    return generate_alerts_usecase(
        SqlLedgerStore(factory), SqlAlertStore(factory), SqlAuditSink(factory), s, actor
    )


def index_documents(s: Settings, store: PgVectorStore) -> tuple[int, int]:
    """Chunk + embed regulations and internal policies into pgvector; returns (chunks, docs)."""
    chunks = load_corpus(s.regulations_dir, s.policies_dir, s.chunk_chars, s.chunk_overlap_chars)
    store.add(chunks)
    return len(chunks), len({c.doc for c in chunks})


def alert_lookup(factory: sessionmaker[Session]) -> Callable[[str], Alert | None]:
    """Read one alert from the database (alerts created after startup are found too)."""
    alerts = SqlAlertStore(factory)

    def lookup(alert_id: str) -> Alert | None:
        rec = alerts.get(alert_id)
        return rec.alert if rec else None

    return lookup


def load_scorer(s: Settings) -> Any:
    """The trained risk model, or None when ``ml/train.py`` has not produced one."""
    from argus.ml.scorer import MODEL_FILE, RiskScorer

    return RiskScorer.load(s.model_dir) if (s.model_dir / MODEL_FILE).exists() else None


def load_shadow_scorer(s: Settings) -> Any:
    """The candidate model for shadow scoring, or None (off, or unusable). Never raises."""
    if s.shadow_model_dir is None:
        return None
    from argus.ml.shadow import load_shadow

    return load_shadow(s.shadow_model_dir)


def rate_limiter(s: Settings) -> RateLimiter:
    """Redis-backed when ``redis_url`` is set (multi-replica), else in-memory."""
    if s.redis_url is not None:
        return RedisRateLimiter.from_url(s.redis_url.get_secret_value())
    return MemoryRateLimiter()


def database_ready(factory: sessionmaker[Session]) -> Callable[[], bool]:
    """Readiness probe: ``SELECT 1`` succeeds."""

    def ready() -> bool:
        with factory() as session:
            return session.execute(text("SELECT 1")).scalar() == 1

    return ready


def build_service(
    s: Settings,
    factory: sessionmaker[Session],
    llm: LLMClient | None = None,
    embedder: Embedder | None = None,
) -> tuple[TriageService, Tools, Callable[[], None]]:
    """Investigation service over PostgreSQL (SQL tools, pgvector, Postgres checkpointer)."""
    store = PgVectorStore(factory, embedder or embedder_from_settings(s))
    tools = Tools(SqlTransactionSource(factory), store, s)  # index used once it has chunks
    saver, close = postgres_checkpointer(s)
    service = TriageService(
        tools,
        llm or llm_from_settings(s),
        s,
        [],
        saver,
        store=SqlInvestigationStore(factory),
        alert_lookup=alert_lookup(factory),
    )
    return service, tools, close


def load_platform(
    s: Settings,
    llm: LLMClient | None = None,
    embedder: Embedder | None = None,
    dispatch: str | None = None,
) -> Platform:
    """Production assembly: PostgreSQL stores, pgvector, checkpointer, dispatcher, limiter."""
    factory = session_factory(s)
    service, tools, close_saver = build_service(s, factory, llm, embedder)
    closers = [close_saver]
    mode = dispatch or s.dispatch_mode
    dispatcher: InvestigationDispatcher
    if mode == "rabbitmq":
        from argus.infrastructure.queue import RabbitDispatcher

        dispatcher = RabbitDispatcher(s.rabbitmq_url.get_secret_value(), s.investigation_queue)
    else:
        executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="investigation")
        dispatcher = InlineDispatcher(Investigator(service), executor)
        closers.append(lambda: executor.shutdown(wait=False, cancel_futures=True))
    return Platform(
        settings=s,
        service=service,
        tools=tools,
        llm=service.llm,
        alerts=SqlAlertStore(factory),
        ledger=SqlLedgerStore(factory),
        audit=SqlAuditSink(factory),
        users=SqlUserStore(factory),
        config=SqlConfigStore(factory),
        dispatcher=dispatcher,
        rate_limiter=rate_limiter(s),
        ready=database_ready(factory),
        scorer=load_scorer(s),
        shadow=load_shadow_scorer(s),
        closers=closers,
    )
