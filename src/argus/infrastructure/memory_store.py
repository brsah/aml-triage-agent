"""In-memory, label-free transaction source (pandas). Used by tests and offline runs;
PostgreSQL deployments use ``argus.database.repositories.SqlTransactionSource``."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pandas as pd

from argus.domain.errors import ToolError
from argus.domain.ledger import ACCOUNT_VIEW_COLUMNS, with_country
from argus.domain.models import CustomerProfile


class InMemoryTransactionSource:
    """Account-view transactions plus customer names, held in DataFrames."""

    def __init__(self, transactions: pd.DataFrame, accounts: pd.DataFrame) -> None:
        tx = with_country(transactions)[ACCOUNT_VIEW_COLUMNS].copy()  # drops e.g. labels
        tx["timestamp"] = pd.to_datetime(tx["timestamp"])
        self.transactions = tx.sort_values(["timestamp", "txn_id"]).reset_index(drop=True)
        self._accounts = accounts.set_index("account_id")
        self._names = self._accounts["customer_name"]
        self._as_of: datetime = self.transactions["timestamp"].max().to_pydatetime()

    @property
    def as_of(self) -> datetime:
        """Timestamp of the newest transaction."""
        return self._as_of

    def account_rows(self, account_id: str) -> pd.DataFrame:
        """All transactions of one account, or ToolError(not_found)."""
        rows = self.transactions[self.transactions["account_id"] == account_id]
        if rows.empty and account_id not in self._names.index:
            raise ToolError("not_found", f"unknown account: {account_id}")
        return rows

    def customer_name(self, account_id: str) -> str:
        """Customer name, or ``"unknown"``."""
        return str(self._names.get(account_id, "unknown"))

    def customer_profile(self, account_id: str) -> CustomerProfile | None:
        """Profile from the accounts frame when it carries KYC columns."""
        if account_id not in self._accounts.index or "customer_id" not in self._accounts:
            return None
        row = self._accounts.loc[account_id]
        opened = row.get("opened_at")
        score: Any = row.get("risk_score")
        return CustomerProfile(
            customer_id=str(row["customer_id"]),
            name=str(row["customer_name"]),
            country=str(row.get("country", "US")),
            occupation=None if pd.isna(row.get("occupation")) else str(row.get("occupation")),
            account_opened_at=None if opened is None or pd.isna(opened) else opened,
            risk_score=None if score is None or pd.isna(score) else float(score),
        )
