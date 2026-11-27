"""RabbitMQ transport for queue-driven investigations (SPEC Section 16).

Durable quorum queue with a dead-letter queue, persistent messages, and publisher confirms,
so an accepted investigation survives broker restarts and a poison message is parked
instead of looping. The worker uses manual acks and ``prefetch`` for back-pressure.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ValidationError

log = logging.getLogger(__name__)


class InvestigationMessage(BaseModel):
    """Queue payload; the worker never trusts anything else in the message."""

    investigation_id: str
    alert_id: str
    actor: str
    trace: dict[str, str] = {}


def queue_arguments(queue: str) -> dict[str, Any]:
    """Quorum queue that dead-letters rejected messages to ``<queue>.dlq``."""
    return {
        "x-queue-type": "quorum",
        "x-dead-letter-exchange": "",
        "x-dead-letter-routing-key": f"{queue}.dlq",
        "x-delivery-limit": 3,
    }


def declare(channel: Any, queue: str) -> None:
    """Declare the work queue and its dead-letter queue (idempotent)."""
    channel.queue_declare(queue=f"{queue}.dlq", durable=True)
    channel.queue_declare(queue=queue, durable=True, arguments=queue_arguments(queue))


class RabbitDispatcher:
    """``InvestigationDispatcher`` that publishes to RabbitMQ with publisher confirms.

    ``BlockingConnection`` is not thread-safe, so publishes are serialised with a lock and
    the connection is re-opened after a failure.
    """

    def __init__(self, url: str, queue: str, connect: Callable[[str], Any] | None = None) -> None:
        self._url = url
        self._queue = queue
        self._connect = connect or _blocking_connection
        self._lock = threading.Lock()
        self._conn: Any = None
        self._channel: Any = None

    def _ensure(self) -> Any:
        if self._channel is None or not getattr(self._channel, "is_open", False):
            self._conn = self._connect(self._url)
            self._channel = self._conn.channel()
            self._channel.confirm_delivery()
            declare(self._channel, self._queue)
        return self._channel

    def dispatch(self, investigation_id: str, alert_id: str, actor: str) -> None:
        """Publish one persistent message; raises if the broker does not confirm it."""
        import pika

        from argus.monitoring.tracing import inject_context

        msg = InvestigationMessage(
            investigation_id=investigation_id,
            alert_id=alert_id,
            actor=actor,
            trace=inject_context(),
        )
        props = pika.BasicProperties(
            content_type="application/json", delivery_mode=2, message_id=investigation_id
        )
        with self._lock:
            for attempt in (1, 2):
                try:
                    self._ensure().basic_publish(
                        exchange="",
                        routing_key=self._queue,
                        body=msg.model_dump_json().encode(),
                        properties=props,
                        mandatory=True,
                    )
                    return
                except Exception:
                    self._channel = None
                    if attempt == 2:
                        raise
                    log.warning("RabbitMQ publish failed; reconnecting", exc_info=True)

    def close(self) -> None:
        """Close the connection."""
        with self._lock:
            if self._conn is not None and getattr(self._conn, "is_open", False):
                self._conn.close()


def _blocking_connection(url: str) -> Any:
    import pika

    params = pika.URLParameters(url)
    params.heartbeat = 60
    params.blocked_connection_timeout = 30
    return pika.BlockingConnection(params)


def handle_delivery(
    body: bytes, run: Callable[[InvestigationMessage], str], already_done: Callable[[str], bool]
) -> str:
    """Process one message; returns ``ack`` or ``reject`` (reject -> dead-letter queue).

    Invalid payloads are rejected. Investigations that are no longer ``running`` (a
    redelivery after success) are acknowledged without re-running. Failures inside the
    investigation are recorded by the investigator and acknowledged, so a broken alert does
    not loop.
    """
    try:
        msg = InvestigationMessage.model_validate(json.loads(body))
    except (ValueError, ValidationError):
        log.error("rejecting malformed investigation message")
        return "reject"
    if already_done(msg.investigation_id):
        log.info("investigation %s already processed; acking", msg.investigation_id)
        return "ack"
    run(msg)
    return "ack"
