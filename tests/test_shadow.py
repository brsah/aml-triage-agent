"""Shadow-mode tests (T98-T101): the candidate can never change or break live scoring."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from ml.train import dataset as synthetic_dataset
from ml.train import fit_shadow, with_relative

from argus.api.app import create_app
from argus.api.platform import in_memory_platform
from argus.application.memory_platform import InMemoryAuditSink, InMemoryLedgerStore
from argus.application.usecases import score_customers, shadow_comparison
from argus.auth.security import hash_password
from argus.cli import cmd_score, cmd_shadow_report
from argus.config import Settings
from argus.domain.ledger import to_ledger
from argus.infrastructure.llm import FakeLLM
from argus.infrastructure.synthetic import generate
from argus.ml.scorer import MODEL_FILE, RiskScorer
from argus.ml.shadow import ShadowScorer, compare, load_shadow

LIVE = Path("models")


@pytest.fixture(scope="module")
def shadow_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A small candidate trained on one synthetic dataset."""
    x, y = synthetic_dataset(1, 150, 40, Settings(_env_file=None))
    out = tmp_path_factory.mktemp("shadow")
    fit_shadow({"synthetic": with_relative(x, y, pd.Series(0, index=x.index))}, out, "test")
    return out


def _stores() -> tuple[InMemoryLedgerStore, InMemoryAuditSink]:
    data = generate(n_accounts=120, days=40, seed=5)
    return InMemoryLedgerStore(to_ledger(data.transactions), data.accounts), InMemoryAuditSink()


def _live_run(shadow: Any) -> tuple[dict[str, float], list[tuple[str, dict[str, Any]]], list[Any]]:
    ledger, audit = _stores()
    scores = score_customers(
        ledger, RiskScorer.load(LIVE), audit, Settings(_env_file=None), "t", shadow
    )
    accounts = ledger.accounts()["account_id"]
    stored = [profile.risk_score for a in accounts if (profile := ledger.customer_profile(a))]
    return scores, [(e.activity, e.details) for e in audit.recent()], stored


def test_t98_live_scoring_is_identical_with_and_without_shadow(
    shadow_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """T98: shadow mode is off by default; when on, returned scores, stored scores and audit
    events are exactly the same, and one summary without customer ids is logged."""
    assert Settings(_env_file=None).shadow_model_dir is None and load_shadow(None) is None
    without = _live_run(None)
    with caplog.at_level(logging.INFO, logger="argus.ml.shadow"):
        assert _live_run(load_shadow(shadow_dir)) == without
    records = [r for r in caplog.records if r.message == "shadow scoring"]
    assert len(records) == 1 and records[0].__dict__["customers"] == len(without[0])
    assert not any(customer in str(records[0].__dict__) for customer in without[0])


def test_t99_a_broken_candidate_never_reaches_live_scoring(
    shadow_dir: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """T99: a missing, corrupt or wrong-feature artifact is ignored, a crash while scoring is
    logged only, and neither scorer accepts the other's artifact."""

    class Crashes:
        meta = ShadowScorer.load(shadow_dir).meta

        def score(self, *_: Any) -> pd.Series:
            raise RuntimeError("boom")

    assert _live_run(Crashes()) == _live_run(None)
    assert "live scores are unaffected" in caplog.text
    assert load_shadow(tmp_path / "missing") is None
    (tmp_path / MODEL_FILE).write_text("not a model")
    assert load_shadow(tmp_path) is None
    assert load_shadow(LIVE) is None
    with pytest.raises(ValueError, match="feature list"):
        RiskScorer.load(shadow_dir)


def test_t100_comparison_is_read_only(shadow_dir: Path) -> None:
    """T100: the comparison lists both scores per customer and stores and audits nothing."""
    ledger, audit = _stores()
    s, live = Settings(_env_file=None), RiskScorer.load(LIVE)
    table = shadow_comparison(ledger, live, ShadowScorer.load(shadow_dir), s)
    assert list(table.columns) == ["live", "shadow", "difference"]
    assert not audit.recent()
    accounts = ledger.accounts()["account_id"]
    profiles = [ledger.customer_profile(a) for a in accounts]
    assert all(p is None or p.risk_score is None for p in profiles)
    assert table["live"].to_dict() == score_customers(ledger, live, audit, s, "t")
    assert table["difference"].abs().is_monotonic_decreasing


def test_t101_compare_and_empty_ledger(shadow_dir: Path) -> None:
    """T101: agreement numbers match a hand calculation; empty data is handled."""
    live = pd.Series({"a": 90.0, "b": 10.0, "c": 60.0})
    out = compare(live, pd.Series({"a": 80.0, "b": 20.0, "c": 40.0}), top=1)
    assert out["both_over_50"] == 1 and out["live_over_50"] == 2 and out["shadow_over_50"] == 1
    assert out["rank_correlation"] == 1 and out["top_1_overlap"] == 1
    assert out["mean_abs_difference"] == pytest.approx(13.3333)
    assert compare(pd.Series(dtype=float), pd.Series(dtype=float)) == {"customers": 0.0}
    assert ShadowScorer.load(shadow_dir).score(pd.DataFrame(), pd.DataFrame()).empty


def test_t102_api_response_is_the_same_even_if_the_candidate_crashes(
    settings: Settings, shadow_dir: Path
) -> None:
    """T102: POST /risk/score and GET /model answer the same with shadow off, on, or crashing."""

    class Crashes:
        def score(self, *_: Any) -> pd.Series:
            raise RuntimeError("boom")

    data = generate(n_accounts=60, days=40, seed=5)
    answers = []
    for shadow in (None, ShadowScorer.load(shadow_dir), Crashes()):
        platform = in_memory_platform(
            settings,
            FakeLLM(["{}"]),
            ledger=to_ledger(data.transactions),
            accounts=data.accounts,
            scorer=RiskScorer.load(LIVE),
        )
        platform.shadow = shadow
        platform.users.create("ana", "analyst", hash_password("correct-horse-battery"))
        client = TestClient(create_app(platform))
        login = {"username": "ana", "password": "correct-horse-battery"}
        token = client.post("/auth/token", data=login).json()["access_token"]
        h = {"Authorization": f"Bearer {token}"}
        scored = client.post("/risk/score", headers=h)
        assert scored.status_code == 200
        answers.append((scored.json(), client.get("/model", headers=h).json()))
    assert answers[0] == answers[1] == answers[2]


def test_t103_cli_commands(
    shadow_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """T103: `argus score` prints the same with a broken candidate directory, and
    `argus shadow-report` prints the comparison, writes the CSV and stores nothing."""
    ledger, audit = _stores()
    monkeypatch.setattr("argus.bootstrap.session_factory", lambda s: None)
    monkeypatch.setattr("argus.database.platform_stores.SqlLedgerStore", lambda f: ledger)
    monkeypatch.setattr("argus.database.platform_stores.SqlAuditSink", lambda f: audit)
    s, out = Settings(_env_file=None), tmp_path / "scores.csv"
    cmd_shadow_report(s, argparse.Namespace(model=shadow_dir, top=3, out=out))
    text = capsys.readouterr().out
    assert "largest disagreements" in text and "rank_correlation" in text
    assert list(pd.read_csv(out)) == ["customer_id", "live", "shadow", "difference"]
    assert not audit.recent()
    printed = []
    for directory in (None, tmp_path / "missing"):
        cmd_score(s.model_copy(update={"shadow_model_dir": directory}), argparse.Namespace())
        printed.append(capsys.readouterr().out)
    assert printed[0] == printed[1] and "scored" in printed[0]
