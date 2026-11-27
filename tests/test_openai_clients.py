"""OpenAI / Azure OpenAI clients over a mock HTTP transport (T58). No network."""

from __future__ import annotations

import json
from typing import Any

import httpx2
import numpy as np
import pytest

from argus.bootstrap import llm_from_settings
from argus.config import Settings
from argus.domain.ports import LLMError
from argus.infrastructure.openai_llm import OpenAIEmbedder, azure_openai_chat, openai_chat

CHAT_REPLY = {
    "id": "c1",
    "object": "chat.completion",
    "created": 0,
    "model": "m",
    "choices": [
        {
            "index": 0,
            "finish_reason": "stop",
            "message": {"role": "assistant", "content": '{"risk_level": "low"}'},
        }
    ],
    "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
}


def _client(seen: list[httpx2.Request], status: int = 200, body: Any = CHAT_REPLY) -> Any:
    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(status, json=body)

    return httpx2.Client(transport=httpx2.MockTransport(handler))


def test_t58_openai_and_azure_clients() -> None:
    """T58: both clients send JSON-schema chat requests to the right URL, parse usage, wrap
    API errors in LLMError, and the embedder returns normalised vectors of the asked size."""
    seen: list[httpx2.Request] = []
    llm = openai_chat("sk-test", "gpt-4o-mini", http_client=_client(seen))
    res = llm.generate([{"role": "user", "content": "hi"}], json_schema={"type": "object"})
    body = json.loads(seen[0].content)
    assert str(seen[0].url).endswith("/chat/completions")
    assert body["response_format"]["type"] == "json_schema" and body["model"] == "gpt-4o-mini"
    assert res.parsed == {"risk_level": "low"}
    assert (res.prompt_tokens, res.completion_tokens) == (11, 7)

    seen.clear()
    azure = azure_openai_chat(
        "key",
        "https://example.openai.azure.com",
        "triage-dep",
        "2024-10-21",
        http_client=_client(seen),
    )
    azure.generate([{"role": "user", "content": "hi"}])
    assert "/openai/deployments/triage-dep/chat/completions" in str(seen[0].url)
    assert seen[0].url.params["api-version"] == "2024-10-21"
    assert json.loads(seen[0].content)["response_format"] == {"type": "json_object"}

    failing = openai_chat("sk", "m", http_client=_client([], 400, {"error": {"message": "bad"}}))
    with pytest.raises(LLMError):
        failing.generate([{"role": "user", "content": "hi"}])

    emb_body = {
        "object": "list",
        "model": "e",
        "data": [
            {"object": "embedding", "index": 1, "embedding": [0.0, 2.0, 0.0, 0.0]},
            {"object": "embedding", "index": 0, "embedding": [3.0, 4.0, 0.0, 0.0]},
        ],
        "usage": {"prompt_tokens": 2, "total_tokens": 2},
    }
    from openai import OpenAI

    seen.clear()
    oa = OpenAI(api_key="sk", http_client=_client(seen, body=emb_body))
    vecs = OpenAIEmbedder(oa, "text-embedding-3-large", dim=4).embed(["a", "b"])
    assert json.loads(seen[0].content)["dimensions"] == 4
    np.testing.assert_allclose(vecs, [[0.6, 0.8, 0, 0], [0, 1, 0, 0]], atol=1e-6)


def test_provider_selection_requires_credentials() -> None:
    """Choosing a hosted provider without credentials fails fast with a clear message."""
    with pytest.raises(ValueError, match="ARGUS_OPENAI_API_KEY"):
        llm_from_settings(Settings(llm_provider="openai", _env_file=None))  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="AZURE_OPENAI_ENDPOINT"):
        llm_from_settings(Settings(llm_provider="azure_openai", _env_file=None))  # type: ignore[call-arg]
    ollama = llm_from_settings(Settings(_env_file=None))  # type: ignore[call-arg]
    assert ollama.model_name == "qwen2.5:3b"
