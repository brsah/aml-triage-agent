"""LLM layer and prompt tests (no network: httpx.post is monkeypatched)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from argus.agents.prompts import assessment_schema
from argus.infrastructure.llm import LLMError, OllamaClient


class _Resp:
    def __init__(self, payload: dict[str, Any], status: int = 200) -> None:
        self._payload, self.status_code = payload, status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("bad", request=httpx.Request("POST", "x"), response=None)  # type: ignore[arg-type]

    def json(self) -> dict[str, Any]:
        return self._payload


def test_ollama_client_parses_response(monkeypatch: pytest.MonkeyPatch) -> None:
    """OllamaClient sends a non-streaming JSON-format request and maps usage fields."""
    seen: dict[str, Any] = {}

    def fake_post(url: str, json: dict[str, Any], timeout: float) -> _Resp:
        seen.update(url=url, body=json, timeout=timeout)
        payload = {"message": {"content": '{"a": 1}'}, "prompt_eval_count": 11, "eval_count": 7}
        return _Resp(payload)

    monkeypatch.setattr(httpx, "post", fake_post)
    client = OllamaClient("qwen2.5:3b", "http://h:1/", temperature=0.1, timeout_s=5)
    res = client.generate([{"role": "user", "content": "hi"}], json_schema={"type": "object"})
    assert res.parsed == {"a": 1} and (res.prompt_tokens, res.completion_tokens) == (11, 7)
    assert seen["url"] == "http://h:1/api/chat" and seen["timeout"] == 5
    assert seen["body"]["stream"] is False and seen["body"]["format"] == {"type": "object"}
    assert seen["body"]["options"]["temperature"] == 0.1


def test_ollama_client_wraps_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Timeouts and malformed responses become LLMError."""

    def timeout(*_: Any, **__: Any) -> _Resp:
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(httpx, "post", timeout)
    with pytest.raises(LLMError):
        OllamaClient("m").generate([{"role": "user", "content": "x"}])
    monkeypatch.setattr(httpx, "post", lambda *a, **k: _Resp({"nope": 1}))
    with pytest.raises(LLMError):
        OllamaClient("m").generate([{"role": "user", "content": "x"}])


def test_assessment_schema_constrains_ids() -> None:
    """Citation and txn id items are enums of the allowed ids; none allowed -> maxItems 0."""
    schema = assessment_schema(["d:1:c0001"], ["T2", "T1", "T2"])
    props = schema["$defs"]["Reason"]["properties"]
    assert props["citations"]["items"]["enum"] == ["d:1:c0001"]
    assert props["txn_ids"]["items"]["enum"] == ["T1", "T2"]
    assert schema["$defs"]["Reason"]["required"] == ["claim", "txn_ids", "citations"]
    empty = assessment_schema([], ["T1"])["$defs"]["Reason"]["properties"]["citations"]
    assert empty["maxItems"] == 0
