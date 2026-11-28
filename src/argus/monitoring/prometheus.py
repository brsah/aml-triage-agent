"""Prometheus metrics (SPEC Section 15). Defined once at import; scraped at ``GET /metrics``.

Names follow the spec; Prometheus conventions add unit suffixes (``_seconds``, ``_total``).
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

LATENCY_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300)

API_REQUESTS = Counter(
    "api_requests_total",
    "HTTP requests by method, route template, and status",
    ["method", "route", "status"],
)
API_LATENCY = Histogram("api_request_duration_seconds", "HTTP request latency", ["method", "route"])
ALERT_GENERATION_LATENCY = Histogram(
    "alert_generation_latency_seconds",
    "Time to run all rules and persist alerts",
    buckets=LATENCY_BUCKETS,
)
ALERTS_CREATED = Counter("alerts_created_total", "Alerts created by rule", ["rule"])
INVESTIGATION_LATENCY = Histogram(
    "investigation_latency_seconds",
    "Agent time from start to the human-approval pause",
    ["status"],
    buckets=LATENCY_BUCKETS,
)
INVESTIGATIONS_IN_PROGRESS = Gauge("investigations_in_progress", "Investigations running now")
INVESTIGATION_FAILURES = Counter("investigation_failures_total", "Investigations that crashed")
LLM_LATENCY = Histogram(
    "llm_latency_seconds", "LLM call latency per investigation", ["model"], buckets=LATENCY_BUCKETS
)
TOKEN_USAGE = Counter("token_usage_total", "LLM tokens", ["model", "kind"])
VERIFIER_FAILURES = Counter("verifier_failures_total", "Verifier failures by code", ["code"])
APPROVAL_TIME = Histogram(
    "approval_time_seconds",
    "Time from the approval pause to the human decision",
    ["decision"],
    buckets=(60, 300, 900, 3600, 4 * 3600, 24 * 3600, 3 * 24 * 3600, 7 * 24 * 3600),
)
RATE_LIMITED = Counter("rate_limited_requests_total", "Requests rejected with 429", ["scope"])
LOGINS = Counter("logins_total", "Login attempts", ["outcome"])


def record_investigation(metrics: dict[str, object], status: str) -> None:
    """Export one finished agent run (from ``RunMetrics``) to Prometheus."""
    model = str(metrics.get("model", "unknown"))
    INVESTIGATION_LATENCY.labels(status=status).observe(_seconds(metrics.get("total_latency_ms")))
    LLM_LATENCY.labels(model=model).observe(_seconds(metrics.get("llm_latency_ms")))
    TOKEN_USAGE.labels(model=model, kind="prompt").inc(_number(metrics.get("prompt_tokens")))
    TOKEN_USAGE.labels(model=model, kind="completion").inc(
        _number(metrics.get("completion_tokens"))
    )
    failures = metrics.get("verifier_failures")
    if isinstance(failures, dict):
        for code, n in failures.items():
            VERIFIER_FAILURES.labels(code=str(code)).inc(_number(n))


def _number(value: object) -> float:
    return float(value) if isinstance(value, int | float) else 0.0


def _seconds(ms: object) -> float:
    return _number(ms) / 1000.0
