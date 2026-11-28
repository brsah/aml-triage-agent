"""OpenAI and Azure OpenAI clients (chat with JSON-schema output, and embeddings).

Both use the official ``openai`` SDK. ``http_client`` lets tests inject a mock transport so
unit tests never touch the network.
"""

from __future__ import annotations

import time
from typing import Any

import numpy as np

from argus.domain.ports import LLMError, LLMResult, Message
from argus.infrastructure.llm import parse_json


class OpenAIChatClient:
    """Chat Completions with ``response_format=json_schema`` (non-strict: the verifier and
    the enum-constrained schema do the enforcing)."""

    def __init__(
        self,
        client: Any,
        model: str,
        temperature: float = 0.0,
        seed: int | None = 42,
    ) -> None:
        self._client = client
        self.model_name = model
        self._temperature = temperature
        self._seed = seed

    def generate(
        self, messages: list[Message], json_schema: dict[str, Any] | None = None
    ) -> LLMResult:
        """Call the model and return text, usage, and latency."""
        if json_schema is not None:
            response_format: dict[str, Any] = {
                "type": "json_schema",
                "json_schema": {"name": "argus_output", "schema": json_schema, "strict": False},
            }
        else:
            response_format = {"type": "json_object"}
        start = time.perf_counter()
        try:
            resp = self._client.chat.completions.create(
                model=self.model_name,
                messages=messages,
                temperature=self._temperature,
                seed=self._seed,
                response_format=response_format,
            )
            text = resp.choices[0].message.content or ""
            usage = resp.usage
        except Exception as exc:  # SDK raises APIError subclasses; normalise for the graph
            raise LLMError(f"{self.model_name} call failed: {type(exc).__name__}: {exc}") from exc
        return LLMResult(
            text=text,
            parsed=parse_json(text),
            prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
            completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
            latency_ms=(time.perf_counter() - start) * 1000,
        )


def openai_chat(
    api_key: str,
    model: str,
    base_url: str | None = None,
    timeout_s: float = 60.0,
    http_client: Any = None,
    **kwargs: Any,
) -> OpenAIChatClient:
    """Chat client for api.openai.com (or a compatible ``base_url``)."""
    from openai import OpenAI

    client = OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=timeout_s,
        max_retries=2,
        http_client=http_client,
    )
    return OpenAIChatClient(client, model, **kwargs)


def azure_openai_chat(
    api_key: str,
    endpoint: str,
    deployment: str,
    api_version: str,
    timeout_s: float = 60.0,
    http_client: Any = None,
    **kwargs: Any,
) -> OpenAIChatClient:
    """Chat client for an Azure OpenAI deployment (the deployment name is the model)."""
    from openai import AzureOpenAI

    client = AzureOpenAI(
        api_key=api_key,
        azure_endpoint=endpoint,
        api_version=api_version,
        timeout=timeout_s,
        max_retries=2,
        http_client=http_client,
    )
    return OpenAIChatClient(client, deployment, **kwargs)


class OpenAIEmbedder:
    """OpenAI/Azure embeddings, shortened to ``dim`` (text-embedding-3 models support it)."""

    def __init__(self, client: Any, model: str, dim: int = 1024, batch: int = 64) -> None:
        self._client = client
        self.name = f"openai:{model}:{dim}"
        self._model = model
        self.dim = dim
        self._batch = batch

    def embed(self, texts: list[str]) -> np.ndarray:
        """Embed in batches; vectors are L2-normalised."""
        rows: list[list[float]] = []
        for i in range(0, len(texts), self._batch):
            resp = self._client.embeddings.create(
                model=self._model, input=texts[i : i + self._batch], dimensions=self.dim
            )
            rows += [d.embedding for d in sorted(resp.data, key=lambda d: d.index)]
        vecs = np.asarray(rows, dtype=np.float32).reshape(len(texts), self.dim)
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        return vecs / np.where(norms == 0, 1.0, norms)

    def embed_query(self, text: str) -> np.ndarray:
        """Queries and passages share one space for OpenAI embeddings."""
        return self.embed([text])
