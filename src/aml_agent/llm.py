"""LLM layer: a small client protocol, a scripted FakeLLM for tests, and an Ollama client."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from pydantic import BaseModel

Message = dict[str, str]


class LLMResult(BaseModel):
    """Raw text plus parsed JSON (if any) and usage numbers."""

    text: str
    parsed: dict[str, Any] | None
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float


class LLMError(RuntimeError):
    """Raised when the LLM backend fails (timeout, connection, bad response)."""


class LLMClient(Protocol):
    """Anything that turns chat messages into an LLMResult."""

    model_name: str

    def generate(
        self, messages: list[Message], json_schema: dict[str, Any] | None = None
    ) -> LLMResult:
        """Generate a completion for ``messages``, optionally constrained to ``json_schema``."""
        ...


def parse_json(text: str) -> dict[str, Any] | None:
    """Parse ``text`` as a JSON object, returning None on any failure."""
    try:
        value = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def _rough_tokens(text: str) -> int:
    """Cheap token estimate for the fake client (~4 chars per token)."""
    return max(1, len(text) // 4)


Script = str | dict[str, Any] | Callable[[list[Message]], str]


class FakeLLM:
    """Scripted LLM for tests. Returns responses in order and repeats the last one.

    Each script item is a raw string, a dict (serialised to JSON), or a callable that
    receives the messages and returns a string.
    """

    model_name = "fake-llm"

    def __init__(self, responses: Sequence[Script]) -> None:
        if not responses:
            raise ValueError("FakeLLM needs at least one response")
        self._responses = list(responses)
        self.calls: list[list[Message]] = []

    def generate(
        self, messages: list[Message], json_schema: dict[str, Any] | None = None
    ) -> LLMResult:
        """Return the next scripted response."""
        item = self._responses[min(len(self.calls), len(self._responses) - 1)]
        self.calls.append(list(messages))
        if callable(item):
            text = item(messages)
        elif isinstance(item, dict):
            text = json.dumps(item)
        else:
            text = item
        prompt = "".join(m["content"] for m in messages)
        return LLMResult(
            text=text,
            parsed=parse_json(text),
            prompt_tokens=_rough_tokens(prompt),
            completion_tokens=_rough_tokens(text),
            latency_ms=1.0,
        )


class OllamaClient:
    """Client for a local Ollama server (``POST /api/chat``, non-streaming)."""

    def __init__(
        self,
        model: str,
        base_url: str = "http://localhost:11434",
        temperature: float = 0.0,
        seed: int = 42,
        num_ctx: int = 8192,
        timeout_s: float = 60.0,
    ) -> None:
        self.model_name = model
        self._url = base_url.rstrip("/") + "/api/chat"
        self._options = {"temperature": temperature, "seed": seed, "num_ctx": num_ctx}
        self._timeout_s = timeout_s

    def generate(
        self, messages: list[Message], json_schema: dict[str, Any] | None = None
    ) -> LLMResult:
        """Call Ollama with JSON-constrained output and return text, usage, and latency."""
        import httpx

        body: dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            "stream": False,
            "format": json_schema if json_schema is not None else "json",
            "options": self._options,
        }
        start = time.perf_counter()
        try:
            resp = httpx.post(self._url, json=body, timeout=self._timeout_s)
            resp.raise_for_status()
            data = resp.json()
            text = str(data["message"]["content"])
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise LLMError(f"ollama call failed: {type(exc).__name__}: {exc}") from exc
        return LLMResult(
            text=text,
            parsed=parse_json(text),
            prompt_tokens=int(data.get("prompt_eval_count", 0)),
            completion_tokens=int(data.get("eval_count", 0)),
            latency_ms=(time.perf_counter() - start) * 1000,
        )
