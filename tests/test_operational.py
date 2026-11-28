"""Operational code paths (T80-T83): worker consume loop, provider factories, engine setup,
document fetching, logging/tracing configuration, Q&A failure handling. All offline."""

from __future__ import annotations

import json
import logging
import signal
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from argus.config import Settings
from argus.domain.ports import LLMError


class _Method:
    def __init__(self, tag: int) -> None:
        self.delivery_tag = tag


class FakeBlockingChannel:
    """Delivers queued bodies to the consumer callback, then stops."""

    def __init__(self, bodies: list[bytes]) -> None:
        self._bodies = bodies
        self.acked: list[int] = []
        self.nacked: list[int] = []
        self.declared: list[str] = []
        self.qos: int | None = None
        self._callback: Any = None

    def queue_declare(self, queue: str, durable: bool, arguments: Any = None) -> None:
        self.declared.append(queue)

    def basic_qos(self, prefetch_count: int) -> None:
        self.qos = prefetch_count

    def basic_consume(self, queue: str, on_message_callback: Any) -> None:
        self._callback = on_message_callback

    def start_consuming(self) -> None:
        for i, body in enumerate(self._bodies, start=1):
            self._callback(self, _Method(i), None, body)

    def basic_ack(self, delivery_tag: int) -> None:
        self.acked.append(delivery_tag)

    def basic_nack(self, delivery_tag: int, requeue: bool) -> None:
        assert requeue is False
        self.nacked.append(delivery_tag)

    def stop_consuming(self) -> None:
        """Stop."""


class FakeBlockingConnection:
    def __init__(self, channel: FakeBlockingChannel) -> None:
        self._channel = channel
        self.is_open = True
        self.callbacks: list[Any] = []

    def channel(self) -> FakeBlockingChannel:
        return self._channel

    def add_callback_threadsafe(self, fn: Any) -> None:
        self.callbacks.append(fn)

    def close(self) -> None:
        self.is_open = False


def test_t80_worker_consumes_acks_and_dead_letters(monkeypatch: pytest.MonkeyPatch) -> None:
    """T80: the worker declares the queues, applies prefetch, runs valid messages, acks
    them, dead-letters malformed ones, installs SIGTERM handling, and releases resources."""
    import pika
    import prometheus_client

    import argus.bootstrap as bootstrap
    from argus import worker

    ran: list[str] = []
    closed: list[bool] = []

    class Store:
        def get(self, investigation_id: str) -> Any:
            return type("R", (), {"status": "running"})()

    class Service:
        store = Store()

    def fake_build_service(s: Settings, factory: Any) -> Any:
        return Service(), None, lambda: closed.append(True)

    class FakeInvestigator:
        def __init__(self, service: Any) -> None:
            self.service = service

        def run(self, investigation_id: str, alert_id: str, actor: str) -> str:
            ran.append(investigation_id)
            return "verified"

    good = json.dumps({"investigation_id": "INV-1", "alert_id": "AL-1", "actor": "a"}).encode()
    channel = FakeBlockingChannel([good, b"garbage"])
    conn = FakeBlockingConnection(channel)
    handlers: dict[int, Any] = {}
    monkeypatch.setattr(bootstrap, "build_service", fake_build_service)
    monkeypatch.setattr(bootstrap, "session_factory", lambda s: None)
    monkeypatch.setattr(worker, "Investigator", FakeInvestigator)
    monkeypatch.setattr(pika, "BlockingConnection", lambda params: conn)
    monkeypatch.setattr(prometheus_client, "start_http_server", lambda port: None)
    monkeypatch.setattr(signal, "signal", lambda sig, fn: handlers.__setitem__(sig, fn))
    monkeypatch.setattr("argus.monitoring.logging.configure_logging", lambda *a, **k: None)

    s = Settings(_env_file=None, worker_prefetch=3, investigation_queue="q")
    worker.run_worker(s)
    assert ran == ["INV-1"] and channel.acked == [1] and channel.nacked == [2]
    assert channel.declared == ["q.dlq", "q"] and channel.qos == 3
    assert not conn.is_open and closed == [True]
    handlers[signal.SIGTERM]()
    assert conn.callbacks == [channel.stop_consuming]


def test_t81_provider_factories_and_engine(tmp_path: Path) -> None:
    """T81: embedder/LLM factories honour the provider setting and refuse missing config;
    the engine is pooled with pre-ping and the libpq URL drops the driver suffix."""
    from argus.bootstrap import embedder_from_settings, libpq_url, llm_from_settings, load_scorer
    from argus.database.session import make_engine, make_session_factory
    from argus.infrastructure.openai_llm import OpenAIEmbedder

    key = SecretStr("sk-test")
    openai = Settings(_env_file=None, embed_provider="openai", openai_api_key=key)
    emb = embedder_from_settings(openai)
    assert isinstance(emb, OpenAIEmbedder) and emb.dim == 1024
    azure = Settings(
        _env_file=None,
        embed_provider="azure_openai",
        azure_openai_api_key=key,
        azure_openai_endpoint="https://x.openai.azure.com",
        azure_openai_embed_deployment="emb",
    )
    assert isinstance(embedder_from_settings(azure), OpenAIEmbedder)
    with pytest.raises(ValueError, match="EMBED_DEPLOYMENT"):
        embedder_from_settings(
            Settings(_env_file=None, embed_provider="azure_openai", azure_openai_api_key=key)
        )
    chat = llm_from_settings(
        Settings(
            _env_file=None,
            llm_provider="azure_openai",
            azure_openai_api_key=key,
            azure_openai_endpoint="https://x.openai.azure.com",
            azure_openai_deployment="gpt",
        )
    )
    assert chat.model_name == "gpt"
    assert llm_from_settings(
        Settings(_env_file=None, llm_provider="openai", openai_api_key=key)
    ).model_name

    s = Settings(_env_file=None, database_url=SecretStr("postgresql+psycopg://u:p@db:5432/argus"))
    engine = make_engine(s)
    assert engine.pool._pre_ping and engine.url.host == "db"  # type: ignore[attr-defined]
    assert make_session_factory(engine).kw["expire_on_commit"] is False
    assert libpq_url(s) == "postgresql://u:p@db:5432/argus"
    assert load_scorer(s.model_copy(update={"model_dir": tmp_path})) is None
    with pytest.raises(ValueError, match="JWT_SECRET"):
        Settings(_env_file=None, environment="production")
    with pytest.raises(ValueError, match="managed database"):
        Settings(_env_file=None, environment="production", jwt_secret=SecretStr("x" * 40))


def test_t82_document_fetching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T82: public documents are downloaded once, non-PDF responses are rejected, existing
    files are skipped, and PDF pages load with page numbers."""
    import httpx

    from argus.rag import documents

    class Resp:
        def __init__(self, content: bytes) -> None:
            self.content = content

        def raise_for_status(self) -> None:
            """OK."""

    calls: list[str] = []

    def fake_get(url: str, **_: Any) -> Resp:
        calls.append(url)
        return Resp(b"%PDF-1.4 fake")

    monkeypatch.setattr(httpx, "get", fake_get)
    fetched = documents.fetch_documents(tmp_path)
    assert sorted(fetched) == sorted(documents.DOC_SOURCES) and len(calls) == 3
    assert documents.fetch_documents(tmp_path) == [] and len(calls) == 3
    (tmp_path / next(iter(documents.DOC_SOURCES))).unlink()
    monkeypatch.setattr(httpx, "get", lambda url, **_: Resp(b"<html>blocked</html>"))
    with pytest.raises(ValueError, match="did not return a PDF"):
        documents.fetch_documents(tmp_path)
    assert documents.load_documents(tmp_path / "missing") == []

    class FakePage:
        def __init__(self, text: str) -> None:
            self._text = text

        def extract_text(self) -> str:
            return self._text

    class FakeReader:
        def __init__(self, path: Path) -> None:
            self.pages = [FakePage("First page-\nword text"), FakePage(""), FakePage("Third")]

    import pypdf

    monkeypatch.setattr(pypdf, "PdfReader", FakeReader)
    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    (pdf_dir / "guide v1.pdf").write_bytes(b"%PDF")
    assert documents.load_documents(pdf_dir) == [
        ("guide_v1", 1, "First pageword text"),
        ("guide_v1", 3, "Third"),
    ]


def test_t83_logging_tracing_and_qa_failures(
    capsys: pytest.CaptureFixture[str], reg_index: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T83: configure_logging emits JSON to stdout, tracing stays off without an endpoint and
    installs an exporter with one, and Q&A degrades to cited evidence when the LLM fails."""
    from argus.infrastructure.llm import FakeLLM
    from argus.monitoring.logging import configure_logging
    from argus.monitoring.tracing import configure_tracing
    from argus.rag.qa import answer_question

    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    try:
        configure_logging("svc", "info", json_logs=True)
        logging.getLogger("argus.t").info("hello", extra={"k": 1})
        line = capsys.readouterr().out.strip().splitlines()[-1]
        assert json.loads(line)["k"] == 1
        configure_logging("svc", "warning", json_logs=False)
        logging.getLogger("argus.t").warning("plain")
        assert "WARNING argus.t plain" in capsys.readouterr().out
    finally:
        root.handlers[:], _ = saved
        root.setLevel(saved[1])
    assert configure_tracing("svc", None, "test") is False
    installed: list[Any] = []
    monkeypatch.setattr("opentelemetry.trace.set_tracer_provider", installed.append)
    assert configure_tracing("svc", "http://127.0.0.1:4318", "test") is True
    (provider,) = installed
    assert provider.resource.attributes["service.name"] == "svc"
    provider.shutdown()

    def boom(_: Any) -> str:
        raise LLMError("down")

    q = "Why are cash deposits below the reporting threshold a red flag?"
    ans = answer_question(reg_index, FakeLLM([boom]), q, threshold=0.1)
    assert "LLM unavailable" in ans.answer and ans.chunks and ans.citations == []
    none = answer_question(reg_index, FakeLLM(["{}"]), "pizza recipe", threshold=0.1)
    assert none.no_answer and none.citations == []
