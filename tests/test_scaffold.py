"""Scaffold smoke tests (not part of T01-T38)."""

from argus.config import Settings
from argus.infrastructure.llm import FakeLLM


def test_settings_defaults(settings: Settings) -> None:
    """Defaults follow SPEC.md 5.2 thresholds."""
    assert settings.structuring_threshold == 10_000
    assert settings.max_retries == 2


def test_fake_llm_scripts_and_repeats_last() -> None:
    """FakeLLM returns scripted items in order, then repeats the last one."""
    llm = FakeLLM(["not json", {"a": 1}])
    assert llm.generate([{"role": "user", "content": "x"}]).parsed is None
    assert llm.generate([{"role": "user", "content": "x"}]).parsed == {"a": 1}
    assert llm.generate([{"role": "user", "content": "x"}]).parsed == {"a": 1}
    assert len(llm.calls) == 3


def test_model_helpers() -> None:
    """Alert de-duplicates txn ids; Chunk renders doc:page:chunk_id citations."""
    from argus.domain.models import Alert, Chunk, RuleHit

    hit = RuleHit(
        rule_id="r", account_id="A", txn_ids=["T1", "T2"], explanation="e", total_amount=1
    )
    alert = Alert(
        alert_id="x", account_id="A", rule_ids=["r"], hits=[hit, hit], total_amount=1, priority=1
    )
    assert alert.txn_ids == ["T1", "T2"]
    assert Chunk(chunk_id="c1", doc="d", page=2, text="t").citation == "d:2:c1"
