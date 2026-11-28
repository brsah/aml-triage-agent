"""Verifier tests (T20-T26). verifier.py must be 100% covered."""

from __future__ import annotations

import copy
import json
import random
import string
from typing import Any

import pytest

from argus.domain.models import Assessment, Evidence, RetrievedChunk
from argus.domain.verifier import extract_amounts, verify

A = dict[str, Any]


def codes(result: Any) -> set[str]:
    return {f.code for f in result.failures}


def test_t20_valid_assessment_passes(
    valid_assessment: A, evidence: Evidence, chunks: list[RetrievedChunk]
) -> None:
    """T20: a grounded, cited assessment passes (as dict, JSON text, or model)."""
    for form in (
        valid_assessment,
        json.dumps(valid_assessment),
        Assessment.model_validate(valid_assessment),
    ):
        result = verify(form, evidence, chunks)
        assert result.passed, result.failures
        assert result.failures == []


def test_t21_citation_not_retrieved(
    valid_assessment: A, evidence: Evidence, chunks: list[RetrievedChunk]
) -> None:
    """T21: a citation that was not retrieved fails with citation_missing."""
    bad = copy.deepcopy(valid_assessment)
    bad["reasons"][0]["citations"] = ["fatf:12:c9999"]
    result = verify(bad, evidence, chunks)
    assert not result.passed and codes(result) == {"citation_missing"}
    assert "fatf:12:c9999" in result.failures[0].detail


def test_t22_unknown_txn(
    valid_assessment: A, evidence: Evidence, chunks: list[RetrievedChunk]
) -> None:
    """T22: a txn_id outside this alert's evidence fails with txn_unknown."""
    bad = copy.deepcopy(valid_assessment)
    bad["reasons"][1]["txn_ids"] = ["T0000020"]  # belongs to account A2
    assert codes(verify(bad, evidence, chunks)) == {"txn_unknown"}


def test_t23_ungrounded_amount(
    valid_assessment: A, evidence: Evidence, chunks: list[RetrievedChunk]
) -> None:
    """T23: an amount not in the evidence (beyond +-1%) fails with number_ungrounded."""
    bad = copy.deepcopy(valid_assessment)
    bad["summary"] = "Deposits totalling $52,300 were made just below the threshold."
    result = verify(bad, evidence, chunks)
    assert codes(result) == {"number_ungrounded"} and "52,300" in result.failures[0].detail
    ok = copy.deepcopy(valid_assessment)
    ok["summary"] = "About $47,900 in cash deposits (within 1% of the total)."
    assert verify(ok, evidence, chunks).passed


def test_t24_guilt_claim(
    valid_assessment: A, evidence: Evidence, chunks: list[RetrievedChunk]
) -> None:
    """T24: 'is a money launderer' and similar guilt claims fail with guilt_claim."""
    for phrase in (
        "The customer is a money launderer.",
        "This is definitely laundering.",
        "She is guilty of structuring.",
    ):
        bad = copy.deepcopy(valid_assessment)
        bad["reasons"][0]["claim"] = phrase
        assert codes(verify(bad, evidence, chunks)) == {"guilt_claim"}, phrase


def test_t25_multiple_failures_all_listed(
    valid_assessment: A, evidence: Evidence, chunks: list[RetrievedChunk]
) -> None:
    """T25: several problems are all reported, not just the first."""
    bad = copy.deepcopy(valid_assessment)
    bad["summary"] = "The account holder is a money launderer who moved $99,999."
    bad["reasons"] = [{"claim": "Deposits.", "txn_ids": ["T9999999"], "citations": ["x:1:c1"]}]
    result = verify(bad, evidence, chunks)
    assert codes(result) == {
        "citation_missing",
        "txn_unknown",
        "number_ungrounded",
        "guilt_claim",
        "high_risk_unsupported",
    }


def test_high_risk_needs_two_supported_reasons(
    valid_assessment: A, evidence: Evidence, chunks: list[RetrievedChunk]
) -> None:
    """High risk with a reason lacking transaction references fails; medium does not."""
    bad = copy.deepcopy(valid_assessment)
    bad["reasons"][1]["txn_ids"] = []
    assert codes(verify(bad, evidence, chunks)) == {"high_risk_unsupported"}
    bad["risk_level"] = "medium"
    assert verify(bad, evidence, chunks).passed


@pytest.mark.parametrize(
    "payload",
    [
        "not json at all",
        "[1, 2, 3]",
        {
            "risk_level": "extreme",
            "summary": "x",
            "reasons": [],
            "recommendation": "close",
            "confidence": 0.5,
        },
        {
            "risk_level": "low",
            "summary": "x",
            "reasons": [],
            "recommendation": "close",
            "confidence": 1.5,
        },
        {"risk_level": "low"},
    ],
)
def test_schema_failures(payload: Any, evidence: Evidence, chunks: list[RetrievedChunk]) -> None:
    """Invalid JSON, wrong enums, out-of-range confidence, and missing fields are schema_invalid."""
    result = verify(payload, evidence, chunks)
    assert not result.passed and codes(result) == {"schema_invalid"}


def test_t26_never_crashes_on_random_input(
    evidence: Evidence, chunks: list[RetrievedChunk]
) -> None:
    """T26: random text and malformed structures always return a VerifyResult."""
    rng = random.Random(0)
    samples: list[Any] = [
        None,
        42,
        3.5,
        [],
        {},
        "",
        "{",
        "null",
        '{"reasons": "x"}',
        {"reasons": [None]},
    ]
    for _ in range(300):
        n = rng.randint(0, 200)
        samples.append("".join(rng.choice(string.printable) for _ in range(n)))
        samples.append(
            {
                "risk_level": rng.choice(["low", "high", 1]),
                "summary": rng.random(),
                "reasons": [{"claim": 5}],
            }
        )
    for s in samples:
        result = verify(s, evidence, chunks)
        assert result.passed is False and result.failures


def test_extract_amounts_ignores_ids_dates_percents_and_counts() -> None:
    """Only money-like numbers are checked: ids, dates, years, percents, small counts skipped."""
    text = (
        "On 2026-01-11 10:00 txn T0000002 (account ACC00012, FIN-2020-A003) moved $9,500.50; "
        "95% left within 24 hours across 5 wires in 2026. "
        "Total 1.2 million, then 47.5k and 12000 USD; "
        "see [fincen_ctr:1:c0003]."
    )
    assert sorted(extract_amounts(text)) == [9_500.5, 12_000, 47_500, 1_200_000]


def test_t53_unsupported_claims_fail(
    valid_assessment: dict[str, Any], evidence: Evidence, chunks: list[RetrievedChunk]
) -> None:
    """T53: a reason with neither txn_ids nor citations, or a medium/high risk without
    reasons, fails claim_unsupported; a low risk with no reasons passes."""
    bare = dict(valid_assessment, risk_level="medium")
    bare["reasons"] = [{"claim": "Looks odd.", "txn_ids": [], "citations": []}]
    res = verify(bare, evidence, chunks)
    assert [f.code for f in res.failures] == ["claim_unsupported"]
    empty = dict(valid_assessment, risk_level="medium", reasons=[])
    assert [f.code for f in verify(empty, evidence, chunks).failures] == ["claim_unsupported"]
    low = dict(valid_assessment, risk_level="low", reasons=[], recommendation="close")
    assert verify(low, evidence, chunks).passed
