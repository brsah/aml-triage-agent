"""Read-only, typed, row-limited investigation tools.

Tools take validated arguments, never SQL or code, are scoped to one account, and return
Pydantic models. Labels are never loaded: only ``eval/`` reads them.
"""

from __future__ import annotations

from datetime import timedelta

from argus.config import Settings
from argus.domain.errors import ToolError
from argus.domain.guardrails import detect_injection, wrap_untrusted
from argus.domain.models import (
    AccountSummary,
    Counterparty,
    CustomerProfile,
    RetrievalResult,
    TransactionView,
)
from argus.domain.ports import TransactionSource, VectorStore

__all__ = ["ToolError", "Tools"]


class Tools:
    """Read-only investigation tools shared by the agent, the API, and the MCP server."""

    def __init__(
        self, store: TransactionSource, index: VectorStore | None, settings: Settings
    ) -> None:
        self.store = store
        self._index = index
        self._index_ready = False
        self.settings = settings

    @property
    def index(self) -> VectorStore | None:
        """The document index, or None while it is empty.

        Emptiness is re-checked until documents appear, so an API or worker started before
        `argus bootstrap`/`argus index` picks the index up without a restart.
        """
        if self._index is not None and not self._index_ready:
            self._index_ready = self._index.count() > 0
        return self._index if self._index_ready else None

    def get_account_summary(self, account_id: str) -> AccountSummary:
        """Counts, totals in/out, active days, and customer name for one account."""
        rows = self.store.account_rows(account_id)
        inflow = rows[rows["direction"] == "in"]
        return AccountSummary(
            account_id=account_id,
            customer_name=self.store.customer_name(account_id),
            n_transactions=len(rows),
            total_in=round(float(inflow["amount"].sum()), 2),
            total_out=round(float(rows.loc[rows["direction"] == "out", "amount"].sum()), 2),
            first_seen=rows["timestamp"].min(),
            last_seen=rows["timestamp"].max(),
            active_days=int(rows["timestamp"].dt.date.nunique()),
            n_cash_deposits=int((inflow["channel"] == "cash").sum()),
        )

    def get_customer_profile(self, account_id: str) -> CustomerProfile | None:
        """KYC profile of the account owner (None when not on file)."""
        self.store.account_rows(account_id)  # raises not_found for unknown accounts
        return self.store.customer_profile(account_id)

    def get_transactions(
        self, account_id: str, days: int = 30, limit: int = 100
    ) -> list[TransactionView]:
        """Newest-first transactions from the last ``days`` days, capped at ``limit`` rows.

        Memos are wrapped as untrusted and scanned for injection attempts.
        """
        if days < 1 or limit < 1:
            raise ToolError("invalid_argument", "days and limit must be >= 1")
        limit = min(limit, self.settings.max_tool_rows)
        rows = self.store.account_rows(account_id)
        rows = rows[rows["timestamp"] >= self.store.as_of - timedelta(days=days)]
        rows = rows.sort_values(["timestamp", "txn_id"], ascending=False).head(limit)
        return [
            TransactionView(
                txn_id=r.txn_id,
                timestamp=r.timestamp,
                counterparty=r.counterparty,
                direction=r.direction,
                amount=r.amount,
                channel=r.channel,
                memo=wrap_untrusted(str(r.memo)),
                country=str(r.country),
                injection_flags=detect_injection(str(r.memo)),
            )
            for r in rows.itertuples(index=False)
        ]

    def get_counterparties(self, account_id: str, top: int = 10) -> list[Counterparty]:
        """Top senders/receivers by total amount."""
        rows = self.store.account_rows(account_id)
        agg = rows.groupby(["counterparty", "direction"], as_index=False).agg(
            n_transactions=("txn_id", "count"), total_amount=("amount", "sum")
        )
        agg = agg.sort_values(["total_amount", "counterparty"], ascending=[False, True])
        top_rows = agg.head(max(1, min(top, 50)))
        columns = ("counterparty", "direction", "n_transactions", "total_amount")
        return [
            Counterparty(
                counterparty=str(cp),
                direction=d,
                n_transactions=int(n),
                total_amount=round(float(t), 2),
            )
            for cp, d, n, t in zip(*(top_rows[c].tolist() for c in columns), strict=True)
        ]

    def search_regulations(
        self, query: str, k: int = 4, doc_type: str | None = None
    ) -> RetrievalResult:
        """Retrieve guidance chunks (RAG) with scores and a no-answer flag.

        ``doc_type`` restricts the search to ``"regulation"`` or ``"policy"`` documents.
        """
        if self.index is None:
            raise ToolError("unavailable", "document index not built; run `argus index`")
        if doc_type not in (None, "regulation", "policy"):
            raise ToolError("invalid_argument", "doc_type must be 'regulation' or 'policy'")
        k = max(1, min(k, 10))
        threshold = self.settings.no_answer_threshold
        return self.index.retrieve(query, k=k, threshold=threshold, doc_type=doc_type)
