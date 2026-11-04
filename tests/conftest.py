"""Shared fixtures. Unit tests use FakeLLM/HashingEmbedder and make no network calls."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from aml_agent.config import Settings
from aml_agent.models import Alert, Evidence, RetrievedChunk
from aml_agent.rag import HashingEmbedder, RagIndex, chunk_pages, load_documents
from aml_agent.rules import generate_alerts
from aml_agent.tools import DataStore, Tools

T0 = datetime(2026, 1, 1, 9, 0)
STRUCTURING_DOC = (
    "Structuring is breaking up cash transactions into amounts below the currency transaction "
    "report threshold of $10,000 to evade reporting. Repeated cash deposits just under the "
    "threshold within a few days are a red flag that may warrant a suspicious activity report."
)
MULE_DOC = (
    "A money mule moves illicit funds for others. Red flags include many incoming transfers "
    "from unrelated senders followed by rapid outgoing wires."
)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Settings pointing at temporary data/runs directories; low no-answer threshold for
    the hashing embedder."""
    return Settings(
        data_dir=tmp_path / "data",
        runs_dir=tmp_path / "runs",
        no_answer_threshold=0.05,
        _env_file=None,  # type: ignore[call-arg]
    )


def _row(
    i: int, acc: str, hours: float, d: str, amt: float, ch: str, cp: str, memo: str = ""
) -> dict[str, Any]:
    return {
        "txn_id": f"T{i:07d}",
        "timestamp": T0 + timedelta(hours=hours),
        "account_id": acc,
        "counterparty": cp,
        "direction": d,
        "amount": amt,
        "channel": ch,
        "memo": memo,
    }


@pytest.fixture
def tx_df() -> pd.DataFrame:
    """A1 structures 5 x 9,500 in ~3 days; A2 is a normal account."""
    rows = [_row(1, "A1", 0, "in", 3_000, "ach", "EMPLOYER-001", "salary")]
    rows += [
        _row(2 + i, "A1", 240 + i * 15, "in", 9_500, "cash", "CASH", "cash deposit")
        for i in range(5)
    ]
    rows += [_row(10 + i, "A1", 300 + i * 24, "out", 42.5, "card", "GROCER") for i in range(6)]
    rows += [_row(20, "A2", 10, "in", 4_200, "ach", "EMPLOYER-002", "salary")]
    rows += [_row(21, "A2", 30, "out", 1_200, "ach", "LANDLORD", "rent")]
    return pd.DataFrame(rows)


@pytest.fixture
def accounts_df() -> pd.DataFrame:
    """Customer names for the two accounts."""
    return pd.DataFrame(
        {"account_id": ["A1", "A2"], "customer_name": ["Maria Garcia", "John Smith"]}
    )


@pytest.fixture
def reg_index(tmp_path: Path) -> RagIndex:
    """Tiny offline regulation index (HashingEmbedder)."""
    d = tmp_path / "regs"
    d.mkdir()
    (d / "structuring_guide.md").write_text(STRUCTURING_DOC)
    (d / "mule_advisory.md").write_text(MULE_DOC)
    return RagIndex.build(chunk_pages(load_documents(d), 200, 40), HashingEmbedder())


@pytest.fixture
def store(tx_df: pd.DataFrame, accounts_df: pd.DataFrame) -> DataStore:
    """In-memory data store over the fixture transactions."""
    return DataStore(tx_df, accounts_df)


@pytest.fixture
def tools(store: DataStore, reg_index: RagIndex, settings: Settings) -> Tools:
    """Read-only tools over the fixture store and index."""
    return Tools(store, reg_index, settings)


@pytest.fixture
def alert(tx_df: pd.DataFrame, settings: Settings) -> Alert:
    """The single structuring alert on A1 (created by the rules)."""
    alerts = generate_alerts(tx_df, settings)
    assert [a.account_id for a in alerts] == ["A1"]
    return alerts[0]


@pytest.fixture
def evidence(tools: Tools, alert: Alert) -> Evidence:
    """Evidence gathered with the real tools."""
    return Evidence(
        alert=alert,
        summary=tools.get_account_summary(alert.account_id),
        transactions=tools.get_transactions(alert.account_id, days=90, limit=200),
        counterparties=tools.get_counterparties(alert.account_id),
    )


@pytest.fixture
def chunks(tools: Tools) -> list[RetrievedChunk]:
    """Retrieved guidance for structuring."""
    return tools.search_regulations("cash deposits below the reporting threshold", k=2).chunks


@pytest.fixture
def valid_assessment(alert: Alert, chunks: list[RetrievedChunk]) -> dict[str, Any]:
    """An assessment that passes every verifier check."""
    ids, cite = alert.txn_ids, chunks[0].citation
    return {
        "risk_level": "high",
        "summary": (
            "Five cash deposits of $9,500.00 totalling $47,500 were made within 3 days, just "
            "below the $10,000 reporting threshold. This may indicate structuring."
        ),
        "reasons": [
            {
                "claim": "Five deposits of 9,500 each within 3 days.",
                "txn_ids": ids,
                "citations": [cite],
            },
            {
                "claim": "Total of 47.5k sits below repeated thresholds.",
                "txn_ids": ids[:2],
                "citations": [f"[{cite}]"],
            },
        ],
        "recommendation": "escalate",
        "confidence": 0.8,
    }
