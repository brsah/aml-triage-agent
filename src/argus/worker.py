"""Investigation worker: consumes RabbitMQ messages and runs the agent to the approval pause.

Scale horizontally by running more workers (each holds ``worker_prefetch`` unacked messages).
SIGTERM stops consuming after the current message, so rolling deploys lose no work.
"""

from __future__ import annotations

import logging
import signal
from typing import Any

from argus.application.usecases import Investigator
from argus.config import Settings
from argus.infrastructure.queue import InvestigationMessage, declare, handle_delivery
from argus.monitoring.tracing import span_from

log = logging.getLogger("argus.worker")


def make_runner(investigator: Investigator) -> Any:
    """Callback that runs one message inside a span continuing the API's trace."""

    def run(msg: InvestigationMessage) -> str:
        with span_from(
            msg.trace,
            "worker.investigate",
            **{"argus.investigation_id": msg.investigation_id, "argus.alert_id": msg.alert_id},
        ):
            return investigator.run(msg.investigation_id, msg.alert_id, msg.actor)

    return run


def make_done_check(investigator: Investigator) -> Any:
    """True when the investigation is no longer ``running`` (redelivered after success)."""

    def done(investigation_id: str) -> bool:
        rec = investigator.service.store.get(investigation_id)
        return rec is None or rec.status != "running"

    return done


def run_worker(s: Settings) -> None:
    """Block consuming the investigation queue until SIGTERM/SIGINT."""
    import pika
    from prometheus_client import start_http_server

    from argus.bootstrap import build_service, session_factory
    from argus.monitoring.logging import configure_logging
    from argus.monitoring.tracing import configure_tracing

    configure_logging("argus-worker", s.log_level, s.json_logs)
    configure_tracing("argus-worker", s.otel_endpoint, s.environment)
    start_http_server(9100)  # worker metrics for Prometheus
    service, _, close_saver = build_service(s, session_factory(s))
    investigator = Investigator(service)
    run, done = make_runner(investigator), make_done_check(investigator)

    params = pika.URLParameters(s.rabbitmq_url.get_secret_value())
    params.heartbeat = 600  # investigations can take minutes on CPU LLMs
    conn = pika.BlockingConnection(params)
    channel = conn.channel()
    declare(channel, s.investigation_queue)
    channel.basic_qos(prefetch_count=s.worker_prefetch)

    def on_message(ch: Any, method: Any, _props: Any, body: bytes) -> None:
        if handle_delivery(body, run, done) == "ack":
            ch.basic_ack(delivery_tag=method.delivery_tag)
        else:
            ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)

    def stop(*_: Any) -> None:
        log.info("shutdown requested; finishing current message")
        conn.add_callback_threadsafe(channel.stop_consuming)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    channel.basic_consume(queue=s.investigation_queue, on_message_callback=on_message)
    log.info("worker consuming %s", s.investigation_queue)
    try:
        channel.start_consuming()
    finally:
        if conn.is_open:
            conn.close()
        close_saver()
