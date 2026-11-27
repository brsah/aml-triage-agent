"""Risk model tests (T74-T76): features, offline training + runtime scoring, integration."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from ml.train import average_precision, roc_auc, train

from argus.api.app import create_app
from argus.api.platform import in_memory_platform
from argus.auth.security import hash_password
from argus.config import Settings
from argus.domain.ledger import to_ledger
from argus.infrastructure.llm import FakeLLM
from argus.ml.features import FEATURES, build_features
from argus.ml.scorer import ModelMetadata, RiskScorer
from tests.test_agent import good_llm_reply

T0 = datetime(2026, 3, 1, 9)


def _view(rows: list[tuple[str, float, str, float, str, str]]) -> pd.DataFrame:
    """(account, day, direction, amount, channel, country) -> account view."""
    return pd.DataFrame(
        [
            {
                "txn_id": f"T{i}",
                "timestamp": T0 + timedelta(days=d),
                "account_id": acc,
                "counterparty": f"CP{i % 3}",
                "direction": direction,
                "amount": amt,
                "channel": ch,
                "memo": "",
                "country": country,
            }
            for i, (acc, d, direction, amt, ch, country) in enumerate(rows)
        ]
    )


def test_t74_features_are_correct_and_label_free() -> None:
    """T74: features match a hand calculation, cover all five spec groups, give zero rows to
    accounts without activity, and never include a label column."""
    view = _view(
        [
            ("A1", 0, "in", 9_500, "cash", "US"),
            ("A1", 1, "in", 9_600, "cash", "US"),
            ("A1", 20, "out", 1_000, "wire", "IR"),
            ("A2", 0, "in", 50, "card", "US"),
        ]
    ).assign(pattern="structuring")  # a leaked label column must be ignored
    accounts = pd.DataFrame(
        {"account_id": ["A1", "A2", "A3"], "opened_at": [T0 - timedelta(days=100)] * 3}
    )
    f = build_features(view, accounts, ["IR"], 10_000)
    assert list(f.columns) == FEATURES and "pattern" not in f.columns
    a1 = f.loc["A1"]
    assert a1["volume_total"] == 20_100 and a1["txn_count"] == 3
    assert a1["near_threshold_cash_count"] == 2 and a1["max_gap_days"] == 19
    assert a1["high_risk_txn_share"] == pytest.approx(1 / 3) and a1["high_risk_amount"] == 1_000
    assert a1["account_age_days"] == 120  # as_of = newest txn (day 20) - opened (day -100)
    assert f.loc["A3"].drop("account_age_days").eq(0).all()


def test_t75_train_score_and_refuse_mismatched_features(tmp_path: Path) -> None:
    """T75: the trainer writes a loadable artifact with holdout metrics; scores are 0-100
    and rank planted typologies above normal accounts; a feature mismatch is refused."""
    meta = train(tmp_path, train_seeds=[1, 2], test_seed=9, n_accounts=150, days=40)
    assert {"roc_auc", "average_precision", "recall_at_0_5"} <= set(meta.metrics)
    assert (tmp_path / "report.md").read_text().count("Caveat") == 1
    scorer = RiskScorer.load(tmp_path)
    from argus.infrastructure.synthetic import SUSPICIOUS_PATTERNS, generate

    data = generate(n_accounts=150, days=40, seed=11)
    scores = scorer.score(build_features(data.transactions, data.accounts, ["IR", "KP"]))
    assert scores.between(0, 100).all() and len(scores) == 150
    bad = set(data.labels.loc[data.labels["pattern"].isin(SUSPICIOUS_PATTERNS), "account_id"])
    assert scores[list(bad)].mean() > scores.drop(list(bad)).mean()
    with pytest.raises(ValueError, match="feature list"):
        RiskScorer(object(), meta.model_copy(update={"features": ["x"]}))
    assert scorer.score(pd.DataFrame()).empty
    y, p = np.array([0, 0, 1, 1]), np.array([0.1, 0.4, 0.35, 0.8])
    assert roc_auc(y, p) == 0.75 and average_precision(y, p) == pytest.approx((1 + 2 / 3) / 2)


class StubScorer:
    """Deterministic scorer: 90 for A1, 10 otherwise."""

    meta = ModelMetadata(
        version="stub",
        trained_at="2026-11-28",
        features=FEATURES,
        n_train=1,
        n_test=1,
        metrics={},
        params={},
        data="stub",
    )

    def score(self, features: pd.DataFrame) -> pd.Series:
        return pd.Series(
            [90.0 if a == "A1" else 10.0 for a in features.index], index=features.index
        )


def test_t76_scores_are_stored_and_used_by_the_agent(
    tx_df: pd.DataFrame, accounts_df: pd.DataFrame, reg_index: Any, settings: Settings
) -> None:
    """T76: POST /risk/score stores per-customer scores (audited), /model shows metadata,
    and the next investigation's deterministic risk includes the ML factor."""
    accounts = accounts_df.assign(
        customer_id=["C1", "C2"],
        country="US",
        occupation="chef",
        opened_at=pd.Timestamp("2020-01-01"),
    )
    platform = in_memory_platform(
        settings,
        FakeLLM([good_llm_reply]),
        reg_index,
        to_ledger(tx_df),
        accounts,
        scorer=StubScorer(),
    )
    platform.users.create("ana", "analyst", hash_password("correct-horse-battery"))
    client = TestClient(create_app(platform))
    tok = client.post("/auth/token", data={"username": "ana", "password": "correct-horse-battery"})
    h = {"Authorization": f"Bearer {tok.json()['access_token']}"}
    assert client.get("/model", headers=h).json()["version"] == "stub"
    assert client.post("/risk/score", headers=h).json()["customers_scored"] == 2
    assert platform.audit.recent(activity="model_scoring")[0].details["model_version"] == "stub"
    profile = platform.tools.get_customer_profile("A1")
    assert profile is not None and profile.risk_score == 90.0
    alert_id = client.post("/alerts/generate", headers=h).json()["created"][0]
    inv = client.post("/investigations/start", headers=h, json={"alert_id": alert_id}).json()
    record = client.get(f"/investigations/{inv['investigation_id']}", headers=h).json()
    factors = record["result"]["report"]["risk_assessment"]["factors"]
    assert any(f["name"] == "ml_score" and f["points"] == 18.0 for f in factors)
