"""Ledger <-> account view and alert severity (T39-T40). Offline."""

from __future__ import annotations

import pandas as pd
from pandas.testing import assert_frame_equal

from argus.config import Settings
from argus.domain.ledger import LEDGER_COLUMNS, to_account_view, to_ledger
from argus.domain.rules import generate_alerts, severity
from argus.infrastructure.synthetic import generate


def _sorted(df: pd.DataFrame) -> pd.DataFrame:
    return df.sort_values(["txn_id", "direction"]).reset_index(drop=True)


def test_t39_ledger_round_trip_preserves_view_and_alerts(settings: Settings) -> None:
    """T39: view -> ledger -> view is lossless on generated data, rules give identical alerts,
    and a transfer between two internal accounts appears once per side."""
    data = generate(n_accounts=60, days=30, seed=7)
    ledger = to_ledger(data.transactions)
    assert list(ledger.columns) == LEDGER_COLUMNS
    assert (ledger["currency"] == "USD").all() and (ledger["amount"] > 0).all()
    view = to_account_view(ledger, set(data.accounts["account_id"]))
    expected = data.transactions.assign(timestamp=pd.to_datetime(data.transactions["timestamp"]))
    assert_frame_equal(_sorted(view), _sorted(expected), check_dtype=False)
    assert generate_alerts(view, settings) == generate_alerts(data.transactions, settings)

    internal = pd.DataFrame(
        [
            {
                "transaction_id": "X1",
                "sender_account": "A1",
                "receiver_account": "A2",
                "amount": 50.0,
                "currency": "USD",
                "country": "US",
                "timestamp": "2026-01-01",
                "channel": "p2p",
                "memo": None,
            }
        ]
    )
    both = to_account_view(internal, {"A1", "A2"})
    assert sorted(zip(both["account_id"], both["direction"], strict=True)) == [
        ("A1", "out"),
        ("A2", "in"),
    ]
    assert set(both["memo"]) == {""}


def test_t40_alert_severity(settings: Settings) -> None:
    """T40: severity is high for >= 2 rules or >= 100k, medium for >= 25k, else low."""
    assert severity(2, 1_000, settings) == "high"
    assert severity(1, 100_000, settings) == "high"
    assert severity(1, 25_000, settings) == "medium"
    assert severity(1, 24_999.99, settings) == "low"
