"""In-memory, label-free transaction source (pandas). Used by tests and offline runs;
PostgreSQL deployments use ``argus.database.repositories.SqlTransactionSource``."""

from __future__ import annotations

from datetime import datetime

import pandas as pd

from argus.domain.errors import ToolError
from argus.domain.ledger import ACCOUNT_VIEW_COLUMNS


class InMemoryTransactionSource:
    """Account-view transactions plus customer names, held in DataFrames."""

    def __init__(self, transactions: pd.DataFrame, accounts: pd.DataFrame) -> None:
        tx = transactions[ACCOUNT_VIEW_COLUMNS].copy()  # drops anything else, e.g. a label
        tx["timestamp"] = pd.to_datetime(tx["timestamp"])
        self.transactions = tx.sort_values(["timestamp", "txn_id"]).reset_index(drop=True)
        self._names = accounts.set_index("account_id")["customer_name"]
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
