"""Queue, logging, rate limiting, and failure handling (T69-T72). No broker, no Redis."""

from __future__ import annotations

import json
import logging
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from argus.api.app import create_app
from argus.api.platform import in_memory_platform
from argus.api.ratelimit import MemoryRateLimiter, RedisRateLimiter
from argus.application.usecases import Investigator
from argus.auth.security import hash_password
from argus.config import Settings
from argus.domain.ledger import to_ledger
from argus.infrastructure.llm import FakeLLM
from argus.infrastructure.queue import (
    InvestigationMessage,
    RabbitDispatcher,
    handle_delivery,
    queue_arguments,
)
from argus.monitoring.logging import JsonFormatter
from argus.monitoring.tracing import inject_context, span_from
from argus.worker import make_done_check, make_runner


class FakeChannel:
    """Records publishes; can be told to fail."""

    def __init__(self, fail: int = 0) -> None:
        self.is_open = True
        self.published: list[dict[str, Any]] = []
        self.declared: list[tuple[str, dict[str, Any] | None]] = []
        self._fail = fail

    def confirm_delivery(self) -> None:
        """Publisher confirms on."""

    def queue_declare(self, queue: str, durable: bool, arguments: Any = None) -> None:
        """Record declarations."""
        assert durable
        self.declared.append((queue, arguments))

    def basic_publish(self, **kw: Any) -> None:
        """Fail the first ``fail`` calls, then record."""
        if self._fail:
            self._fail -= 1
            self.is_open = False
            raise ConnectionError("broker gone")
        self.published.append(kw)


class FakeConnection:
    """Hands out channels from a list."""

    def __init__(self, channels: list[FakeChannel]) -> None:
        self._channels = channels
        self.is_open = True

    def channel(self) -> FakeChannel:
        """Next channel."""
        return self._channels.pop(0)

    def close(self) -> None:
        """Close."""
        self.is_open = False


def test_t69_queue_dispatch_and_delivery_semantics() -> None:
    """T69: messages are persistent, confirmed, and carry trace context; a dropped
    connection is retried once; malformed messages are dead-lettered; redeliveries of
    finished investigations are acked without re-running."""
    channels = [FakeChannel(fail=1), FakeChannel()]
    dispatcher = RabbitDispatcher("amqp://x", "q", connect=lambda _: FakeConnection(channels))
    dispatcher.dispatch("INV-1", "AL-1", "analyst")
    (pub,) = dispatcher._channel.published  # type: ignore[union-attr]
    assert pub["routing_key"] == "q" and pub["properties"].delivery_mode == 2
    assert json.loads(pub["body"])["investigation_id"] == "INV-1"
    assert queue_arguments("q")["x-dead-letter-routing-key"] == "q.dlq"

    ran: list[str] = []

    def run(msg: InvestigationMessage) -> str:
        ran.append(msg.investigation_id)
        return "verified"

    body = pub["body"]
    assert handle_delivery(b"not json", run, lambda _: False) == "reject"
    assert handle_delivery(b'{"alert_id": "x"}', run, lambda _: False) == "reject"
    assert handle_delivery(body, run, lambda _: True) == "ack" and ran == []
    assert handle_delivery(body, run, lambda _: False) == "ack" and ran == ["INV-1"]

    always_down = RabbitDispatcher(
        "amqp://x",
        "q",
        connect=lambda _: FakeConnection([FakeChannel(fail=1), FakeChannel(fail=1)]),
    )
    with pytest.raises(ConnectionError):
        always_down.dispatch("INV-2", "AL-2", "analyst")


def test_t70_json_logs_carry_trace_ids() -> None:
    """T70: log lines are single JSON objects with level, logger, message, extra fields, and
    the active trace/span ids; trace context round-trips through a queue message."""
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider

    provider = TracerProvider()
    tracer = provider.get_tracer("t")
    record = logging.LogRecord("argus.x", logging.INFO, __file__, 1, "hello %s", ("w",), None)
    record.investigation_id = "INV-9"
    with tracer.start_as_current_span("s") as span:
        line = JsonFormatter("argus-test").format(record)
        carrier = inject_context()
        trace_id = format(span.get_span_context().trace_id, "032x")
    out = json.loads(line)
    assert out["message"] == "hello w" and out["level"] == "INFO" and out["logger"] == "argus.x"
    assert out["investigation_id"] == "INV-9" and out["service"] == "argus-test"
    assert out["trace_id"] == trace_id and len(out["span_id"]) == 16
    assert trace.get_tracer_provider() is not None
    assert "traceparent" in carrier and trace_id in carrier["traceparent"]
    with span_from(carrier, "child"):
        pass  # no-op global provider: must not raise


class FakeRedis:
    """Minimal pipeline-capable counter store."""

    def __init__(self, broken: bool = False) -> None:
        self.counts: dict[str, int] = {}
        self.broken = broken

    def pipeline(self) -> FakeRedis:
        """Pipelines run immediately here."""
        self._ops: list[tuple[str, str]] = []
        return self

    def incr(self, key: str) -> None:
        """Queue an INCR."""
        self._ops.append(("incr", key))

    def expire(self, key: str, _ttl: int) -> None:
        """Queue an EXPIRE."""
        self._ops.append(("expire", key))

    def execute(self) -> list[int]:
        """Apply queued INCRs."""
        if self.broken:
            raise ConnectionError("redis down")
        results = []
        for op, key in self._ops:
            if op == "incr":
                self.counts[key] = self.counts.get(key, 0) + 1
                results.append(self.counts[key])
            else:
                results.append(1)
        return results


def test_t71_rate_limiters() -> None:
    """T71: both limiters allow ``limit`` hits per window then refuse with a retry hint;
    a new window resets; Redis failures fail open."""
    now = [1000.0]
    mem = MemoryRateLimiter(clock=lambda: now[0])
    assert [mem.hit("k", 3)[0] for _ in range(4)] == [True, True, True, False]
    assert 1 <= mem.hit("k", 3)[1] <= 61
    assert mem.hit("other", 3)[0]
    now[0] += 60
    assert mem.hit("k", 3)[0]
    redis = RedisRateLimiter(FakeRedis())
    assert [redis.hit("k", 2)[0] for _ in range(3)] == [True, True, False]
    assert RedisRateLimiter(FakeRedis(broken=True)).hit("k", 0)[0] is True


def test_t72_failures_are_recorded_not_hidden(
    tx_df: pd.DataFrame, accounts_df: pd.DataFrame, settings: Settings
) -> None:
    """T72: an agent crash marks the investigation failed and reopens the alert; a queue
    outage at dispatch returns 503 and leaves no investigation stuck in 'running'."""

    def explode(*_: Any) -> str:
        raise RuntimeError("model server exploded")

    platform = in_memory_platform(settings, FakeLLM(["{}"]), None, to_ledger(tx_df), accounts_df)
    platform.users.create("ana", "analyst", hash_password("correct-horse-battery"))
    # Make the graph itself crash (not just the LLM, which is retried as a normal failure).
    platform.service.graph.invoke = explode  # type: ignore[method-assign]
    client = TestClient(create_app(platform))
    token = client.post(
        "/auth/token", data={"username": "ana", "password": "correct-horse-battery"}
    ).json()["access_token"]
    h = {"Authorization": f"Bearer {token}"}
    alert_id = client.post("/alerts/generate", headers=h).json()["created"][0]
    started = client.post("/investigations/start", headers=h, json={"alert_id": alert_id}).json()
    assert started["status"] == "failed"
    assert client.get(f"/alerts/{alert_id}", headers=h).json()["status"] == "open"
    events = platform.audit.recent(activity="investigation")
    assert events[0].details["event"] == "failed" and "exploded" in events[0].details["error"]

    class DownDispatcher:
        def dispatch(self, *_: Any) -> None:
            raise ConnectionError("queue down")

    platform.dispatcher = DownDispatcher()
    resp = client.post("/investigations/start", headers=h, json={"alert_id": alert_id})
    assert resp.status_code == 503
    assert all(r.status != "running" for r in platform.investigations.list())

    investigator = Investigator(platform.service)
    run, done = make_runner(investigator), make_done_check(investigator)
    msg = InvestigationMessage(investigation_id="INV-x", alert_id=alert_id, actor="ana")
    assert done("INV-x")  # unknown investigation: nothing to run
    platform.investigations.create("INV-x", alert_id, "ana")
    assert not done("INV-x") and run(msg) == "failed" and done("INV-x")
