"""Settings: rule thresholds, RAG parameters, model names, database URL, and paths.

Every value can be overridden with an ``ARGUS_``-prefixed environment variable
(for example ``ARGUS_LLM_MODEL=llama3.2:3b``) or a ``.env`` file.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Project settings with safe local defaults."""

    model_config = SettingsConfigDict(env_prefix="ARGUS_", env_file=".env", extra="ignore")

    # Paths
    data_dir: Path = Path("data")
    runs_dir: Path = Path("runs")

    # Database (SQLAlchemy URL, psycopg 3 driver). Credentials come from the environment or a
    # secrets manager in deployed environments; this default only matches the local compose.
    database_url: SecretStr = SecretStr("postgresql+psycopg://argus:argus@localhost:5432/argus")
    db_pool_size: int = 5
    db_echo: bool = False

    # Structuring: >= N cash deposits in [band*T, T) within W days whose sum > T.
    structuring_threshold: float = 10_000.0
    structuring_band: float = 0.9
    structuring_min_count: int = 4
    structuring_window_days: int = 5
    # Rapid pass-through: out >= ratio * in within H hours, in >= min amount.
    passthrough_ratio: float = 0.9
    passthrough_hours: int = 24
    passthrough_min_amount: float = 20_000.0
    # Fan-in: >= K distinct senders within W days.
    fanin_min_senders: int = 10
    fanin_window_days: int = 7
    # High-risk geography: any transaction with a counterparty country on this list (ISO
    # 3166-1 alpha-2) and amount >= min. Default: comprehensively sanctioned / FATF
    # "call for action" jurisdictions; banks replace it with their own list.
    high_risk_countries: list[str] = ["CU", "IR", "KP", "SY", "MM"]
    geo_min_amount: float = 0.0
    # Abnormal velocity: transactions in the last W days >= multiplier x the account's
    # baseline rate (per W days, over the prior B days) and >= min count.
    velocity_window_days: int = 7
    velocity_baseline_days: int = 21
    velocity_multiplier: float = 4.0
    velocity_min_txns: int = 25
    # Dormant account: a gap of >= D days without transactions, then >= min amount moved
    # within R days of reactivation. The demo data spans 60 days, so D defaults to 30;
    # production programmes typically use 180 days or more.
    dormant_days: int = 30
    dormant_reactivation_days: int = 14
    dormant_min_amount: float = 5_000.0
    # Alert severity: high if >= 2 rules or total >= high; medium if total >= medium.
    severity_high_amount: float = 100_000.0
    severity_medium_amount: float = 25_000.0

    # RAG. bge-large-en-v1.5 reads up to 512 tokens; 1,200-character chunks (~250-300
    # tokens) stay well inside that. BGE cosine scores run higher than MiniLM's, so the
    # no-answer threshold is provisional until `make eval` recalibrates it on real documents.
    embed_model: str = "BAAI/bge-large-en-v1.5"
    embed_dim: int = 1024
    embed_query_instruction: str = "Represent this sentence for searching relevant passages: "
    chunk_chars: int = 1200
    chunk_overlap_chars: int = 200
    retrieve_k: int = 4
    policy_k: int = 2
    no_answer_threshold: float = 0.6

    # LLM provider: "ollama" (local, default), "openai", or "azure_openai".
    llm_provider: Literal["ollama", "openai", "azure_openai"] = "ollama"
    openai_api_key: SecretStr | None = None
    openai_base_url: str | None = None
    openai_model: str = "gpt-4o-mini"
    azure_openai_endpoint: str | None = None
    azure_openai_api_key: SecretStr | None = None
    azure_openai_api_version: str = "2024-10-21"
    azure_openai_deployment: str | None = None
    # Embedding provider: local sentence-transformers (BGE, default) or OpenAI/Azure
    # text-embedding-3 shortened to embed_dim so the pgvector column stays the same.
    embed_provider: Literal["sentence_transformers", "openai", "azure_openai"] = (
        "sentence_transformers"
    )
    openai_embed_model: str = "text-embedding-3-large"
    azure_openai_embed_deployment: str | None = None

    # Ollama
    ollama_url: str = "http://localhost:11434"
    llm_model: str = "qwen2.5:3b"
    llm_temperature: float = 0.0
    llm_seed: int = 42
    llm_num_ctx: int = 8192
    llm_timeout_s: float = 60.0
    max_retries: int = 2

    # Tools / evidence
    max_tool_rows: int = 200
    evidence_days: int = 90
    prompt_max_txns: int = 15
    prompt_chunk_words: int = 120

    # API (replaced by JWT/RBAC in Phase 3)
    api_key: str = "dev-key"

    @property
    def generated_dir(self) -> Path:
        """Directory for generated files (labels for eval/ml only; gitignored)."""
        return self.data_dir / "generated"

    @property
    def regulations_dir(self) -> Path:
        """Directory holding public regulatory PDFs/Markdown."""
        return self.data_dir / "regulations"

    @property
    def policies_dir(self) -> Path:
        """Directory holding internal policy documents (Markdown)."""
        return self.data_dir / "policies"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (cached)."""
    return Settings()
