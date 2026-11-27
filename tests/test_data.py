"""Synthetic data generator tests (T01-T03)."""

from __future__ import annotations

from pandas.testing import assert_frame_equal

from argus.infrastructure.synthetic import (
    SUSPICIOUS_PATTERNS,
    generate,
    load_accounts,
    load_transactions,
    save,
)


def test_t01_same_seed_identical() -> None:
    """T01: generator with the same seed twice gives identical data."""
    a = generate(n_accounts=120, days=30, seed=7)
    b = generate(n_accounts=120, days=30, seed=7)
    assert_frame_equal(a.transactions, b.transactions)
    assert_frame_equal(a.labels, b.labels)
    assert_frame_equal(a.accounts, b.accounts)
    c = generate(n_accounts=120, days=30, seed=8)
    assert not a.transactions.equals(c.transactions)


def test_t02_plants_each_pattern() -> None:
    """T02: labels contain all 3 suspicious patterns (plus benign look-alikes)."""
    data = generate(n_accounts=200, days=60, seed=42)
    patterns = set(data.labels["pattern"])
    assert set(SUSPICIOUS_PATTERNS) <= patterns
    assert any(p.startswith("benign_") for p in patterns)


def test_t03_transactions_have_no_label_column(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """T03: the transactions table (in memory and on disk) has no label column."""
    data = generate(n_accounts=60, days=20, seed=1)
    forbidden = {"pattern", "label", "is_suspicious", "evasive"}
    assert not forbidden & set(data.transactions.columns)
    save(data, tmp_path)
    assert not forbidden & set(load_transactions(tmp_path).columns)
    assert not forbidden & set(load_accounts(tmp_path).columns)
