"""OpenTelemetry distributed tracing (SPEC Section 15).

``configure_tracing`` installs an OTLP/HTTP exporter when ``ARGUS_OTEL_ENDPOINT`` is set (an
OpenTelemetry Collector, Jaeger, Tempo, X-Ray via ADOT, Azure Monitor via collector, ...).
Without it the global no-op tracer is used, so spans cost almost nothing in tests.
Trace context crosses RabbitMQ through the message's ``trace`` field (W3C traceparent).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import propagate, trace

TRACER_NAME = "argus"


def tracer() -> trace.Tracer:
    """The Argus tracer (no-op until a provider is configured)."""
    return trace.get_tracer(TRACER_NAME)


def configure_tracing(service_name: str, endpoint: str | None, environment: str) -> bool:
    """Install a batch OTLP exporter; returns False when tracing stays disabled."""
    if not endpoint:
        return False
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource.create(
        {"service.name": service_name, "deployment.environment": environment}
    )
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint.rstrip("/") + "/v1/traces"))
    )
    trace.set_tracer_provider(provider)
    return True


def instrument_fastapi(app: Any) -> None:
    """Server spans for every request (route templates, not raw paths)."""
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="health,metrics")


def instrument_sqlalchemy(engine: Any) -> None:
    """Client spans for every SQL statement (parameters are not recorded)."""
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    SQLAlchemyInstrumentor().instrument(engine=engine)  # type: ignore[no-untyped-call]


def inject_context() -> dict[str, str]:
    """Current trace context as W3C headers (for queue messages)."""
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier


@contextmanager
def span_from(carrier: dict[str, str], name: str, **attributes: Any) -> Iterator[trace.Span]:
    """A span that continues the trace whose context is in ``carrier``."""
    ctx = propagate.extract(carrier)
    with tracer().start_as_current_span(name, context=ctx, attributes=attributes) as span:
        yield span
