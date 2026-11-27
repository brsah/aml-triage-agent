"""Per-run latency, token, retry, and verifier-failure metrics (runs/metrics.jsonl)."""

from __future__ import annotations

import json
import math
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class RunMetrics(BaseModel):
    """Metrics for one triage run."""

    run_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    alert_id: str
    model: str
    prompt_version: str
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    node_latency_ms: dict[str, float] = Field(default_factory=dict)
    llm_latency_ms: float = 0.0
    total_latency_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    llm_calls: int = 0
    attempts: int = 0
    retries: int = 0
    verifier_failures: dict[str, int] = Field(default_factory=dict)
    first_attempt_passed: bool | None = None
    final_status: str | None = None


def add_latency(metrics: dict[str, Any], node: str, ms: float) -> dict[str, Any]:
    """Return a copy of ``metrics`` with ``ms`` added to ``node``'s latency."""
    latency = dict(metrics.get("node_latency_ms", {}))
    latency[node] = round(latency.get(node, 0.0) + ms, 3)
    return {**metrics, "node_latency_ms": latency}


def append_jsonl(path: Path, record: BaseModel | dict[str, Any]) -> None:
    """Append one JSON line to ``path`` (creating parent directories)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = record.model_dump_json() if isinstance(record, BaseModel) else json.dumps(record)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read all JSON lines from ``path`` (empty list if missing)."""
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def percentile(values: list[float], p: float) -> float:
    """Linear-interpolated percentile (``p`` in [0, 100]); NaN for an empty list."""
    if not values:
        return math.nan
    xs = sorted(values)
    pos = (len(xs) - 1) * p / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)
