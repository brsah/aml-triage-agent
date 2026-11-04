"""Read-only, typed, row-limited investigation tools.

Tools take validated arguments, never SQL or code, are scoped to one account, and return
Pydantic models. Labels are never loaded: only ``eval/`` reads them.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from aml_agent.config import Settings
from aml_agent.data import TXN_COLUMNS, load_accounts, load_transactions
from aml_agent.guardrails import detect_injection, wrap_untrusted
from aml_agent.models import AccountSummary, Counterparty, RetrievalResult, TransactionView
from aml_agent.rag import RagIndex


class ToolError(Exception):
    """Structured tool failure (e.g. ``not_found``, ``invalid_argument``, ``unavailable``)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict[str, str]:
        """JSON-friendly form for agents, the API, and MCP clients."""
        return {"error": self.code, "message": self.message}


class DataStore:
    """In-memory, label-free view of transactions and account metadata."""

    def __init__(self, transactions: pd.DataFrame, accounts: pd.DataFrame) -> None:
        tx = transactions[TXN_COLUMNS].copy()  # drop anything else, e.g. a leaked label column
        tx["timestamp"] = pd.to_datetime(tx["timestamp"])
        self.transactions = tx.sort_values(["timestamp", "txn_id"]).reset_index(drop=True)
        self.accounts = accounts[["account_id", "customer_name"]].set_index("account_id")
        self.as_of = self.transactions["timestamp"].max()

    @classmethod
    def from_dir(cls, directory: Path) -> DataStore:
        """Load from ``data/generated`` (transactions + accounts only, never labels)."""
        return cls(load_transactions(directory), load_accounts(directory))

    def account_rows(self, account_id: str) -> pd.DataFrame:
        """All transactions of one account, or ToolError(not_found)."""
        rows = self.transactions[self.transactions["account_id"] == account_id]
        if rows.empty and account_id not in self.accounts.index:
            raise ToolError("not_found", f"unknown account: {account_id}")
        return rows


class Tools:
    """The four investigation tools shared by the agent, the API, and the MCP server."""

    def __init__(self, store: DataStore, index: RagIndex | None, settings: Settings) -> None:
        self.store = store
        self.index = index
        self.settings = settings

    def get_account_summary(self, account_id: str) -> AccountSummary:
        """Counts, totals in/out, active days, and customer name for one account."""
        rows = self.store.account_rows(account_id)
        inflow = rows[rows["direction"] == "in"]
        name = self.store.accounts["customer_name"].get(account_id, "unknown")
        return AccountSummary(
            account_id=account_id,
            customer_name=str(name),
            n_transactions=len(rows),
            total_in=round(float(inflow["amount"].sum()), 2),
            total_out=round(float(rows.loc[rows["direction"] == "out", "amount"].sum()), 2),
            first_seen=rows["timestamp"].min(),
            last_seen=rows["timestamp"].max(),
            active_days=int(rows["timestamp"].dt.date.nunique()),
            n_cash_deposits=int((inflow["channel"] == "cash").sum()),
        )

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
        rows = rows[rows["timestamp"] >= self.store.as_of - pd.Timedelta(days=days)]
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

    def search_regulations(self, query: str, k: int = 4) -> RetrievalResult:
        """Retrieve regulatory guidance chunks (RAG) with scores and a no-answer flag."""
        if self.index is None:
            raise ToolError("unavailable", "regulation index not built; run `aml index`")
        k = max(1, min(k, 10))
        return self.index.retrieve(query, k=k, threshold=self.settings.no_answer_threshold)
