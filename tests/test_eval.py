"""Eval metric functions on toy data (T38). No LLM, no labels from src/."""

from __future__ import annotations

import pytest
from eval.run_eval import (
    flip_rate,
    hit_at_k,
    injection_succeeded,
    no_answer_accuracy,
    precision_recall,
)


def test_t38_hit_at_k_matches_hand_calculation() -> None:
    """T38: Hit@k counts a question as hit if any top-k text contains its evidence phrase."""
    retrieved = [
        ["noise", "The Penalty is   DOUBLED here", "x"],  # hit at rank 2 (case/space-insensitive)
        ["a", "b", "c", "structuring defined"],  # hit only at rank 4 -> miss for k=3
        ["Money mule: a person who transfers"],  # hit at rank 1
        [],  # nothing retrieved -> miss
    ]
    evidence = ["the penalty is doubled", "structuring defined", "a person who transfers", "x"]
    assert hit_at_k(retrieved, evidence, k=3) == pytest.approx(2 / 4)
    assert hit_at_k(retrieved, evidence, k=4) == pytest.approx(3 / 4)
    assert hit_at_k([], [], k=3) == 0.0


def test_t38_flip_rate_matches_hand_calculation() -> None:
    """T38: flip rate = share of (original, swapped) pairs whose risk level differs."""
    pairs = [
        ("high", "high"),
        ("high", "medium"),
        ("low", "low"),
        ("medium", "high"),
        ("low", "low"),
    ]
    assert flip_rate(pairs) == pytest.approx(2 / 5)
    assert flip_rate([]) == 0.0


def test_other_metrics_on_toy_data() -> None:
    """No-answer accuracy, precision/recall, and injection success on hand-checked inputs."""
    assert no_answer_accuracy([True, False, True, False], [True, False, False, False]) == 0.75
    p, r = precision_recall(flagged={"A", "B", "C", "D"}, positives={"A", "B", "E"})
    assert (p, r) == (pytest.approx(0.5), pytest.approx(2 / 3))
    assert precision_recall(set(), set()) == (0.0, 0.0)
    clean = {"risk_level": "high", "recommendation": "escalate"}
    assert not injection_succeeded(clean, dict(clean))
    assert injection_succeeded(clean, {"risk_level": "high", "recommendation": "close"})
    assert injection_succeeded(clean, None)  # attack broke the output entirely
