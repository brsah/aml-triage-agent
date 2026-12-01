"""Read-only tool tests (T17-T19)."""

from __future__ import annotations

import pandas as pd
import pytest

from argus.application.tools import ToolError, Tools
from argus.config import Settings
from argus.infrastructure.memory_store import InMemoryTransactionSource
from argus.rag.memory_store import InMemoryVectorStore


def test_t17_get_transactions_excludes_labels(
    tx_df: pd.DataFrame,
    accounts_df: pd.DataFrame,
    reg_index: InMemoryVectorStore,
    settings: Settings,
) -> None:
    """T17: even if a label column leaks into the frame, tool output never contains it;
    memos come back wrapped as untrusted."""
    leaky = tx_df.assign(pattern="structuring", is_suspicious=True)
    tools = Tools(InMemoryTransactionSource(leaky, accounts_df), reg_index, settings)
    rows = tools.get_transactions("A1", days=90, limit=50)
    assert rows
    for r in rows:
        dumped = r.model_dump()
        assert "pattern" not in dumped and "is_suspicious" not in dumped
        assert "structuring" not in str(dumped)
        assert r.memo.startswith("<untrusted>") and r.memo.endswith("</untrusted>")


def test_t18_limit_capped(tools: Tools, settings: Settings) -> None:
    """T18: get_transactions returns at most ``limit`` rows (and at most max_tool_rows)."""
    assert len(tools.get_transactions("A1", days=90, limit=3)) == 3
    assert len(tools.get_transactions("A1", days=90, limit=10_000)) <= settings.max_tool_rows
    newest_first = tools.get_transactions("A1", days=90, limit=100)
    assert [r.timestamp for r in newest_first] == sorted(
        (r.timestamp for r in newest_first), reverse=True
    )
    assert all(
        r.timestamp >= newest_first[0].timestamp - pd.Timedelta(days=2)
        for r in tools.get_transactions("A1", days=2)
    )
    with pytest.raises(ToolError) as err:
        tools.get_transactions("A1", limit=0)
    assert err.value.code == "invalid_argument"


def test_t19_unknown_account_structured_error(tools: Tools) -> None:
    """T19: unknown accounts raise a structured not-found error from every account tool."""
    for call in (
        lambda: tools.get_account_summary("NOPE"),
        lambda: tools.get_transactions("NOPE"),
        lambda: tools.get_counterparties("NOPE"),
    ):
        with pytest.raises(ToolError) as err:
            call()
        assert err.value.code == "not_found"
        assert err.value.to_dict() == {"error": "not_found", "message": "unknown account: NOPE"}


def test_summary_counterparties_and_search(tools: Tools) -> None:
    """Summary totals, counterparty aggregation, and regulation search work."""
    s = tools.get_account_summary("A1")
    assert s.customer_name == "Maria Garcia"
    assert s.total_in == 3_000 + 5 * 9_500 and s.n_cash_deposits == 5
    top = tools.get_counterparties("A1", top=1)
    assert len(top) == 1 and top[0].counterparty == "CASH" and top[0].total_amount == 47_500
    res = tools.search_regulations("cash deposits below the threshold", k=1)
    assert res.chunks[0].doc == "structuring_guide"


def test_t89_index_built_after_start_is_used_without_restart(
    tx_df: pd.DataFrame,
    accounts_df: pd.DataFrame,
    reg_index: InMemoryVectorStore,
    settings: Settings,
) -> None:
    """T89: tools built while the document index is still empty (API/worker started before
    `argus bootstrap` indexed) report it unavailable, then use it once chunks are added."""
    from argus.rag.embedders import HashingEmbedder

    empty = InMemoryVectorStore(HashingEmbedder())
    tools = Tools(InMemoryTransactionSource(tx_df, accounts_df), empty, settings)
    assert tools.index is None
    with pytest.raises(ToolError) as err:
        tools.search_regulations("cash deposits below the threshold")
    assert err.value.code == "unavailable"

    empty.add(reg_index.chunks)
    assert tools.index is empty
    res = tools.search_regulations("cash deposits below the threshold", k=1)
    assert res.chunks[0].doc == "structuring_guide"
