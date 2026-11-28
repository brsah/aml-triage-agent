"""Integration tests against real RabbitMQ and Redis (T78-T79). Marked ``integration``; CI
starts both as service containers. Skipped locally unless the URLs are set."""

from __future__ import annotations

import json
import os
import uuid

import pytest

from argus.api.ratelimit import RedisRateLimiter
from argus.infrastructure.queue import RabbitDispatcher, declare

pytestmark = pytest.mark.integration


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(f"{name} not set")
    return value


def test_t78_rabbitmq_round_trip_and_dead_letter() -> None:
    """T78: a dispatched investigation is durable and consumable; a rejected message lands
    in the dead-letter queue."""
    import pika

    url = _env("ARGUS_TEST_RABBITMQ_URL")
    queue = f"argus.test.{uuid.uuid4().hex[:8]}"
    RabbitDispatcher(url, queue).dispatch("INV-it", "AL-it", "analyst")
    conn = pika.BlockingConnection(pika.URLParameters(url))
    try:
        ch = conn.channel()
        declare(ch, queue)
        method, props, body = ch.basic_get(queue)
        assert method is not None and props.delivery_mode == 2
        assert json.loads(body)["investigation_id"] == "INV-it"
        ch.basic_nack(method.delivery_tag, requeue=False)
        dead = None
        for _ in range(50):
            dead = ch.basic_get(f"{queue}.dlq", auto_ack=True)
            if dead[0] is not None:
                break
            conn.sleep(0.1)
        assert dead is not None and dead[0] is not None
        ch.queue_delete(queue)
        ch.queue_delete(f"{queue}.dlq")
    finally:
        conn.close()


def test_t79_redis_rate_limit_is_shared_across_instances() -> None:
    """T79: two limiter instances (two API replicas) share one counter in Redis."""
    url = _env("ARGUS_TEST_REDIS_URL")
    key = f"it-{uuid.uuid4().hex}"
    a, b = RedisRateLimiter.from_url(url), RedisRateLimiter.from_url(url)
    results = [a.hit(key, 3)[0], b.hit(key, 3)[0], a.hit(key, 3)[0], b.hit(key, 3)[0]]
    assert results == [True, True, True, False]
