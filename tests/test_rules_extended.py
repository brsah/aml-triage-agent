"""New detection rules (T49-T52): high-risk geography, abnormal velocity, dormant account."""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd

from argus.config import Settings
from argus.domain.rules import (
    RULE_IDS,
    abnormal_velocity,
    dormant_account,
    generate_alerts,
    high_risk_geography,
)
from argus.infrastructure.synthetic import SUSPICIOUS_PATTERNS, generate

T0 = datetime(2026, 1, 1, 9, 0)


def frame(rows: list[tuple[str, float, str, float, str]]) -> pd.DataFrame:
    """(account, day offset, direction, amount, country) -> account view."""
    return pd.DataFrame(
        [
            {
                "txn_id": f"T{i:05d}",
                "timestamp": T0 + timedelta(days=d),
                "account_id": acc,
                "counterparty": f"CP{i}",
                "direction": direction,
                "amount": amt,
                "channel": "wire",
                "memo": "",
                "country": country,
            }
            for i, (acc, d, direction, amt, country) in enumerate(rows)
        ]
    )


def test_t49_high_risk_geography(settings: Settings) -> None:
    """T49: transfers with a listed country hit (case-insensitive); others and a missing
    country column do not."""
    df = frame(
        [("A1", 0, "out", 5_000, "ir"), ("A1", 1, "in", 100, "US"), ("A2", 0, "out", 9e4, "DE")]
    )
    hits = high_risk_geography(df, settings)
    assert [(h.account_id, h.txn_ids) for h in hits] == [("A1", ["T00000"])]
    assert "IR" in hits[0].explanation and hits[0].total_amount == 5_000
    assert high_risk_geography(df.drop(columns="country"), settings) == []


def test_t50_abnormal_velocity(settings: Settings) -> None:
    """T50: a 7-day burst >= 4x the 21-day baseline and >= 25 txns hits; a steady account
    and a burst below the minimum count do not."""
    steady = [("A1", d + 0.1 * k, "out", 20, "US") for d in range(35) for k in range(1)]
    burst = [("A1", 30 + (k % 6), "out", 30, "US") for k in range(30)]
    small = [("A2", d, "out", 20, "US") for d in range(35)] + [
        ("A2", 30 + (k % 6), "out", 30, "US") for k in range(10)
    ]
    hits = abnormal_velocity(frame(steady + burst + small), settings)
    assert [h.account_id for h in hits] == ["A1"]
    assert len(hits[0].txn_ids) >= 30 and "x)" in hits[0].explanation
    assert abnormal_velocity(frame(steady), settings) == []


def test_t51_dormant_account(settings: Settings) -> None:
    """T51: a 40-day gap followed by >= 5,000 within 14 days hits; a short gap or a small
    reactivation does not."""
    df = frame(
        [
            ("A1", 0, "in", 100, "US"),
            ("A1", 40, "in", 6_000, "US"),
            ("A1", 41, "out", 5_500, "US"),
            ("A2", 0, "in", 100, "US"),
            ("A2", 10, "in", 9_000, "US"),
            ("A3", 0, "in", 100, "US"),
            ("A3", 50, "in", 200, "US"),
        ]
    )
    hits = dormant_account(df, settings)
    assert [(h.account_id, h.txn_ids, h.total_amount) for h in hits] == [
        ("A1", ["T00001", "T00002"], 11_500)
    ]
    assert "40 days" in hits[0].explanation


def test_t52_generator_plants_and_rules_detect_all_six(settings: Settings) -> None:
    """T52: the generator plants all six typologies and each rule alerts on every
    non-evasive planted account of its typology."""
    data = generate(n_accounts=500, days=60, seed=42)
    assert set(SUSPICIOUS_PATTERNS) <= set(data.labels["pattern"])
    assert set(RULE_IDS) == set(SUSPICIOUS_PATTERNS)
    alerts = {a.account_id: set(a.rule_ids) for a in generate_alerts(data.transactions, settings)}
    plain = data.labels[~data.labels["evasive"] & data.labels["pattern"].isin(RULE_IDS)]
    for acc, pattern in zip(plain["account_id"], plain["pattern"], strict=True):
        assert pattern in alerts.get(acc, set()), (acc, pattern)
