"""Rules engine tests (T04-T12)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd

from argus.config import Settings
from argus.domain.rules import fan_in, generate_alerts, rapid_pass_through, structuring
from argus.infrastructure.synthetic import generate

T0 = datetime(2026, 1, 1, 9, 0)
Row = tuple[str, float, str, float, str, str]  # account, hours offset, direction, amount, ch, cp


def make_df(rows: list[Row]) -> pd.DataFrame:
    """Build a transactions frame from compact tuples."""
    records = [
        {
            "txn_id": f"T{i:04d}",
            "timestamp": T0 + timedelta(hours=h),
            "account_id": acc,
            "counterparty": cp,
            "direction": d,
            "amount": amt,
            "channel": ch,
            "memo": "",
        }
        for i, (acc, h, d, amt, ch, cp) in enumerate(rows)
    ]
    return pd.DataFrame.from_records(records)


def cash_deposits(n: int, amount: float, every_hours: float, acc: str = "A1") -> list[Row]:
    """n cash deposits spaced every_hours apart."""
    return [(acc, i * every_hours, "in", amount, "cash", "CASH") for i in range(n)]


def test_t04_structuring_hit() -> None:
    """T04: 5 deposits of 9,500 in 3 days -> hit with those txn_ids."""
    df = make_df(cash_deposits(5, 9_500, 15))
    hits = structuring(df, Settings(_env_file=None))
    assert len(hits) == 1
    assert sorted(hits[0].txn_ids) == sorted(df["txn_id"])
    assert hits[0].total_amount == 47_500


def test_t05_single_large_deposit_no_hit() -> None:
    """T05: one deposit of 47,500 -> no structuring hit."""
    df = make_df(cash_deposits(1, 47_500, 1))
    assert structuring(df, Settings(_env_file=None)) == []


def test_t06_structuring_spread_out_no_hit() -> None:
    """T06: the same deposits spread over 20 days -> no hit."""
    df = make_df(cash_deposits(5, 9_500, 24 * 5))
    assert structuring(df, Settings(_env_file=None)) == []


def test_t07_pass_through_hit() -> None:
    """T07: in 50k, out 48k within 6 hours -> hit."""
    df = make_df(
        [
            ("A1", 0, "in", 50_000, "wire", "EXT-1"),
            ("A1", 4, "out", 30_000, "wire", "EXT-2"),
            ("A1", 6, "out", 18_000, "wire", "EXT-3"),
        ]
    )
    hits = rapid_pass_through(df, Settings(_env_file=None))
    assert len(hits) == 1
    assert sorted(hits[0].txn_ids) == ["T0000", "T0001", "T0002"]


def test_t08_pass_through_slow_no_hit() -> None:
    """T08: outflow 10 days later -> no hit."""
    df = make_df(
        [("A1", 0, "in", 50_000, "wire", "EXT-1"), ("A1", 240, "out", 48_000, "wire", "EXT-2")]
    )
    assert rapid_pass_through(df, Settings(_env_file=None)) == []


def test_t09_fan_in_threshold() -> None:
    """T09: K-1 distinct senders -> no hit; K senders -> hit."""
    s = Settings(_env_file=None)
    k = s.fanin_min_senders

    def senders(n: int) -> pd.DataFrame:
        return make_df([("A1", i * 6, "in", 500, "p2p", f"P-{i}") for i in range(n)])

    assert fan_in(senders(k - 1), s) == []
    hits = fan_in(senders(k), s)
    assert len(hits) == 1 and len(hits[0].txn_ids) == k


def test_t10_benign_payroll_no_structuring_or_fan_in() -> None:
    """T10: a payroll account (one funding inflow, many salary outflows) is not
    structuring or fan-in, whether hand-built or produced by the generator."""
    s = Settings(_env_file=None)
    rows: list[Row] = [("P1", 0, "in", 60_000, "wire", "CORP FUNDING")]
    rows += [("P1", 1 + i * 0.05, "out", 2_900, "ach", f"EMP-{i}") for i in range(20)]
    df = make_df(rows)
    assert structuring(df, s) == [] and fan_in(df, s) == []

    data = generate(n_accounts=300, days=60, seed=42)
    payroll = set(data.labels.loc[data.labels["pattern"] == "benign_payroll", "account_id"])
    assert payroll
    hit_accounts = {h.account_id for h in structuring(data.transactions, s)}
    hit_accounts |= {h.account_id for h in fan_in(data.transactions, s)}
    assert not payroll & hit_accounts


def test_t11_every_hit_has_explanation_and_txns() -> None:
    """T11: every rule hit has a non-empty explanation and txn_ids that exist."""
    data = generate(n_accounts=300, days=60, seed=42)
    s = Settings(_env_file=None)
    ids = set(data.transactions["txn_id"])
    hits = (
        structuring(data.transactions, s)
        + rapid_pass_through(data.transactions, s)
        + fan_in(data.transactions, s)
    )
    assert hits
    for h in hits:
        assert h.explanation.strip()
        assert h.txn_ids and set(h.txn_ids) <= ids


def test_t12_alert_ids_stable() -> None:
    """T12: same data (even reordered) -> same alert_ids; alerts sorted by priority."""
    s = Settings(_env_file=None)
    df = generate(n_accounts=200, days=60, seed=3).transactions
    a = generate_alerts(df, s)
    b = generate_alerts(df.sample(frac=1.0, random_state=0), s)
    assert a and [x.alert_id for x in a] == [x.alert_id for x in b]
    assert len({x.account_id for x in a}) == len(a)  # one alert per account
    assert [x.priority for x in a] == sorted((x.priority for x in a), reverse=True)
    multi = [x for x in a if len(x.rule_ids) > 1]
    for x in multi:
        assert x.priority == len(x.rule_ids) * x.total_amount
