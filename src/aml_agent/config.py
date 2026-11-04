"""Settings: rule thresholds, RAG parameters, model name, and paths.

Every value can be overridden with an ``AML_``-prefixed environment variable
(for example ``AML_LLM_MODEL=llama3.2:3b``) or a ``.env`` file.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Project settings with safe local defaults."""

    model_config = SettingsConfigDict(env_prefix="AML_", env_file=".env", extra="ignore")

    # Paths
    data_dir: Path = Path("data")
    runs_dir: Path = Path("runs")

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

    # RAG. all-MiniLM-L6-v2 truncates input at 256 word-pieces, so chunks are
    # ~200 words (not the spec's ~500) to keep the whole chunk visible to the embedder.
    embed_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    chunk_words: int = 200
    chunk_overlap: int = 40
    retrieve_k: int = 4
    no_answer_threshold: float = 0.30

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

    # API
    api_key: str = "dev-key"

    @property
    def generated_dir(self) -> Path:
        """Directory for generated parquet files (gitignored)."""
        return self.data_dir / "generated"

    @property
    def regulations_dir(self) -> Path:
        """Directory holding regulatory PDFs/Markdown."""
        return self.data_dir / "regulations"

    @property
    def index_dir(self) -> Path:
        """Directory for the FAISS index and chunk metadata."""
        return self.data_dir / "index"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (cached)."""
    return Settings()
