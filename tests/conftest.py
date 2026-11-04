"""Shared fixtures. Unit tests use FakeLLM and make no network calls."""

from __future__ import annotations

import pytest

from aml_agent.config import Settings


@pytest.fixture
def settings(tmp_path):  # type: ignore[no-untyped-def]
    """Settings pointing at a temporary data/runs directory."""
    return Settings(data_dir=tmp_path / "data", runs_dir=tmp_path / "runs", _env_file=None)
