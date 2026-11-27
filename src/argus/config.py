"""Settings: rule thresholds, RAG parameters, model names, database URL, and paths.

Every value can be overridden with an ``ARGUS_``-prefixed environment variable
(for example ``ARGUS_LLM_MODEL=llama3.2:3b``) or a ``.env`` file.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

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
    no_answer_threshold: float = 0.6

    # LLM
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
