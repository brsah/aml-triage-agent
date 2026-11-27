"""Ledger <-> account-view conversion.

The database stores transactions as a ledger (``sender_account -> receiver_account``, as in
the spec). Rules and tools work on an account-centric view: one row per (internal account,
transaction) with ``direction`` and ``counterparty`` seen from that account. A transfer
between two internal accounts therefore appears twice in the view, once per side.
"""

from __future__ import annotations

from collections.abc import Collection

import pandas as pd

LEDGER_COLUMNS = [
    "transaction_id",
    "sender_account",
    "receiver_account",
    "amount",
    "currency",
    "country",
    "timestamp",
    "channel",
    "memo",
]
ACCOUNT_VIEW_COLUMNS = [
    "txn_id",
    "timestamp",
    "account_id",
    "counterparty",
    "direction",
    "amount",
    "channel",
    "memo",
    "country",
]
DEFAULT_COUNTRY = "US"


def with_country(view: pd.DataFrame) -> pd.DataFrame:
    """The view with a ``country`` column (counterparty country), defaulting to domestic."""
    if "country" in view:
        return view.assign(country=view["country"].fillna(DEFAULT_COUNTRY))
    return view.assign(country=DEFAULT_COUNTRY)


def to_ledger(
    view: pd.DataFrame, currency: str = "USD", country: str = DEFAULT_COUNTRY
) -> pd.DataFrame:
    """Convert an account view (one side per row) into ledger rows.

    ``in`` rows become ``counterparty -> account``; ``out`` rows ``account -> counterparty``.
    Optional ``currency``/``country`` columns on ``view`` override the defaults.
    """
    inflow = view["direction"] == "in"
    ledger = pd.DataFrame(
        {
            "transaction_id": view["txn_id"],
            "sender_account": view["counterparty"].where(inflow, view["account_id"]),
            "receiver_account": view["account_id"].where(inflow, view["counterparty"]),
            "amount": view["amount"],
            "currency": view.get("currency", currency),
            "country": view.get("country", country),
            "timestamp": pd.to_datetime(view["timestamp"]),
            "channel": view["channel"],
            "memo": view["memo"].fillna(""),
        }
    )
    return ledger.drop_duplicates("transaction_id").reset_index(drop=True)


def to_account_view(ledger: pd.DataFrame, internal_accounts: Collection[str]) -> pd.DataFrame:
    """Expand ledger rows into the account view for every internal account involved."""
    internal = set(internal_accounts)
    base = {
        "txn_id": ledger["transaction_id"],
        "timestamp": pd.to_datetime(ledger["timestamp"]),
        "amount": ledger["amount"].astype(float),
        "channel": ledger["channel"],
        "memo": ledger["memo"].fillna(""),
        "country": ledger["country"].fillna(DEFAULT_COUNTRY),
    }
    received = pd.DataFrame(
        {
            **base,
            "account_id": ledger["receiver_account"],
            "counterparty": ledger["sender_account"],
            "direction": "in",
        }
    )
    sent = pd.DataFrame(
        {
            **base,
            "account_id": ledger["sender_account"],
            "counterparty": ledger["receiver_account"],
            "direction": "out",
        }
    )
    view = pd.concat([received, sent], ignore_index=True)
    view = view[view["account_id"].isin(internal)]
    view = view.sort_values(["timestamp", "txn_id", "direction"]).reset_index(drop=True)
    return view[ACCOUNT_VIEW_COLUMNS]
