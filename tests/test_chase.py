"""CHASE-AML loader and combined-model tests (T93-T95) on tiny generated files; no downloads."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from ml import chase
from ml.train import balanced_weights, train, train_combined, train_tide

from argus.ml.scorer import RiskScorer
from tests.test_tide import write_tide

ROWS = [
    # date, time, sender, receiver, amount, type, sender place, receiver place
    ("2026-01-01", "09:00:00", "A", "B", 100.0, "cash", "London", "Leeds"),
    ("2026-01-02", "09:00:00", "A", "C", 200.0, "ACH", "London", "Mexico"),
    ("2026-02-28", "23:00:00", "B", "A", 300.0, "cheque", "Leeds", "London"),
    ("2026-03-02", "00:00:00", "A", "B", 999.0, "ACH", "London", "Leeds"),  # day 60: outside
]


def write_chase(directory: Path, rows: list[tuple[object, ...]], labels: list[int]) -> None:
    """Write ``rows`` in the CHASE-AML core layout."""
    frame = pd.DataFrame(rows, columns=chase.COLUMNS).assign(Is_suspicious=labels)
    frame.to_csv(directory / chase.TRANSACTIONS, index=False)


def test_t93_chase_view_is_label_free_and_limited_to_the_window(tmp_path: Path) -> None:
    """T93: the view has both sides of each payment inside the window, cash without a named
    counterparty, UK cities as domestic, and no label unless the caller asks for it."""
    write_chase(tmp_path, ROWS, [0, 1, 0, 1])
    view = chase.account_view(tmp_path, days=60, share=1.0, chunk_rows=2)
    assert "Is_suspicious" not in view
    assert len(view) == 6 and 999.0 not in set(view["amount"])
    cash = view[view["channel"] == "cash"]
    assert set(cash["counterparty"]) == {chase.CASH} and set(cash["direction"]) == {"in", "out"}
    abroad = view[view["country"] != chase.HOME]
    assert list(zip(abroad["account_id"], abroad["country"], strict=True)) == [("A", "Mexico")]
    assert "Is_suspicious" in chase.account_view(tmp_path, share=1.0, extra=["Is_suspicious"])


def test_t94_account_sample_is_stable_and_keeps_whole_histories() -> None:
    """T94: the account sample has the requested share and does not depend on row order."""
    ids = pd.Series([f"ACC{i:09d}" for i in range(20_000)])
    picked = chase.sampled(ids, 0.05)
    assert picked.mean() == pytest.approx(0.05, abs=0.01)
    shuffled = ids.sample(frac=1, random_state=1)
    assert chase.sampled(shuffled, 0.05).sort_index().equals(picked)


def test_t95_combined_training_tests_every_model_on_chase(tmp_path: Path) -> None:
    """T95: sources and classes get equal weight; all three models are measured on all three
    test sets, CHASE-AML stays out of training, and existing models cannot be overwritten."""
    y = pd.Series([1, 0, 0, 0, 1, 0])
    source = pd.Series(["a", "a", "a", "a", "b", "b"])
    weights = balanced_weights(y, source)
    assert np.isclose(weights[source == "a"].sum(), weights[source == "b"].sum())
    assert np.isclose(weights[y == 1].sum(), weights[y == 0].sum())

    tide_dir, chase_dir, live = tmp_path / "t", tmp_path / "c", tmp_path / "models"
    tide_dir.mkdir()
    chase_dir.mkdir()
    write_tide(tide_dir)
    rows, labels = [], []
    for i in range(400):
        day = f"2026-01-{1 + i // 20:02d}"
        rows.append((day, "10:00:00", f"S{i}", f"R{i}", 50.0 + i, "ACH", "London", "Leeds"))
        labels.append(int(i % 5 == 0))
    write_chase(chase_dir, rows, labels)
    train(live, train_seeds=[1], test_seed=9, n_accounts=100, days=40)
    train_tide(tide_dir, live / "tide", live)
    results = train_combined(tide_dir, chase_dir, live / "combined", live)
    assert set(results) == {"synthetic", "Tide", "CHASE-AML"}
    assert all(set(by_model) == {"live", "Tide-only", "combined"} for by_model in results.values())
    assert results["CHASE-AML"]["live"]["test_positives"] > 0
    assert "CHASE" not in RiskScorer.load(live / "combined").meta.data
    assert "Best single feature" in (live / "combined" / "report.md").read_text()
    for taken in (live, live / "tide"):
        with pytest.raises(ValueError, match="existing model"):
            train_combined(tide_dir, chase_dir, taken, live)
