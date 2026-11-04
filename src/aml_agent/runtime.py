"""Wires settings, data, index, tools, LLM, and the triage service for the API/CLI/MCP."""

from __future__ import annotations

from dataclasses import dataclass

from aml_agent.agent import TriageService
from aml_agent.config import Settings
from aml_agent.llm import LLMClient, OllamaClient
from aml_agent.models import Alert
from aml_agent.rag import Embedder, RagIndex, SentenceTransformerEmbedder
from aml_agent.rules import generate_alerts, load_alerts, save_alerts
from aml_agent.tools import DataStore, Tools


@dataclass
class Runtime:
    """Everything a front end (API, CLI, MCP) needs."""

    settings: Settings
    tools: Tools
    llm: LLMClient
    alerts: list[Alert]
    service: TriageService

    @classmethod
    def create(
        cls, tools: Tools, llm: LLMClient, settings: Settings, alerts: list[Alert]
    ) -> Runtime:
        """Assemble a runtime from already-built parts (used by tests)."""
        return cls(settings, tools, llm, alerts, TriageService(tools, llm, settings, alerts))


def ollama_from_settings(s: Settings) -> OllamaClient:
    """OllamaClient configured from settings."""
    return OllamaClient(
        s.llm_model, s.ollama_url, s.llm_temperature, s.llm_seed, s.llm_num_ctx, s.llm_timeout_s
    )


def load_index(s: Settings, embedder: Embedder | None = None) -> RagIndex | None:
    """Load the saved FAISS index, or None if `aml index` has not been run."""
    if not (s.index_dir / "meta.json").exists():
        return None
    return RagIndex.load(s.index_dir, embedder or SentenceTransformerEmbedder(s.embed_model))


def load_runtime(s: Settings, llm: LLMClient | None = None) -> Runtime:
    """Load generated data, alerts (computing them if missing), and the index from disk."""
    store = DataStore.from_dir(s.generated_dir)
    alerts_path = s.generated_dir / "alerts.json"
    if alerts_path.exists():
        alerts = load_alerts(alerts_path)
    else:
        alerts = generate_alerts(store.transactions, s)
        save_alerts(alerts, alerts_path)
    tools = Tools(store, load_index(s), s)
    return Runtime.create(tools, llm or ollama_from_settings(s), s, alerts)
