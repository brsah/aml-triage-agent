"""Deterministic checks that block hallucinated or unsafe assessments.

``verify`` never raises: every problem becomes a ``Failure`` and *all* failures are returned,
so they can be sent back to the LLM on retry.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from pydantic import ValidationError

from argus.domain.models import Assessment, Chunk, Evidence, Failure, VerifyResult

_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{1,2}:\d{2}(?::\d{2})?)?|\b\d{1,2}:\d{2}\b")
_SCALED = re.compile(r"(\d+(?:\.\d+)?)\s?(k|thousand|m|mn|million)\b", re.IGNORECASE)
_MIXED_ID = re.compile(r"\b(?=[\w-]*[A-Za-z])(?=[\w-]*\d)[\w-]+\b")
_NUMBER = re.compile(
    r"(\$\s?)?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(\s?%|\s?(?:usd|dollars)\b)?", re.IGNORECASE
)
_SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6}
GUILT_PATTERNS = [
    r"\bis an? (money )?launderer",
    r"\b(definitely|certainly|clearly|undoubtedly)\b.{0,20}\b(launder\w*|guilty|criminal|fraud\w*)",
    r"\b(is|are|was) guilty\b",
    r"\bcommitted (a crime|fraud|money laundering)",
    r"\b(is|are) (a )?criminals?\b",
    r"\bproven to (be|have)\b",
    r"\bconfirmed (money laundering|launderer|criminal)",
]
_GUILT = re.compile("|".join(GUILT_PATTERNS), re.IGNORECASE)


def extract_amounts(text: str) -> list[float]:
    """Money-like numbers in ``text``.

    Skipped: ids mixing letters and digits (T0000012, ACC00001), dates/times, percentages,
    years (1900-2100) and plain integers below 1,000 (counts, hours, days).
    """
    text = _DATE.sub(" ", text)
    text = _SCALED.sub(lambda m: f"{float(m[1]) * _SCALE[m[2].lower()]:.2f}", text)
    text = _MIXED_ID.sub(" ", text)
    amounts = []
    for m in _NUMBER.finditer(text):
        dollar, whole, frac, suffix = m.groups()
        if suffix and "%" in suffix:
            continue
        value = float(whole.replace(",", "") + (frac or ""))
        explicit = bool(dollar or suffix or "," in whole)
        if explicit or (value >= 1000 and not (frac is None and 1900 <= value <= 2100)):
            amounts.append(value)
    return amounts


def parse_assessment(
    raw: Assessment | dict[str, Any] | str | Any,
) -> tuple[Assessment | None, list[Failure]]:
    """Coerce raw LLM output into an Assessment, or return (None, schema failures)."""
    if isinstance(raw, Assessment):
        return raw, []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            return None, [Failure(code="schema_invalid", detail=f"not valid JSON: {exc.msg}")]
    try:
        return Assessment.model_validate(raw), []
    except ValidationError as exc:
        failures = [
            Failure(
                code="schema_invalid",
                detail=f"{'.'.join(map(str, e['loc'])) or 'root'}: {e['msg']}",
            )
            for e in exc.errors()
        ]
        return None, failures


def _texts(a: Assessment) -> list[tuple[str, str]]:
    """(location, text) pairs that must be grounded."""
    return [("summary", a.summary)] + [
        (f"reasons[{i}].claim", r.claim) for i, r in enumerate(a.reasons)
    ]


def _check_citations(a: Assessment, chunks: Sequence[Chunk]) -> list[Failure]:
    allowed = {c.citation for c in chunks}
    return [
        Failure(
            code="citation_missing", detail=f"reasons[{i}] cites {cite!r}, which was not retrieved"
        )
        for i, r in enumerate(a.reasons)
        for cite in r.citations
        if cite.strip().strip("[]").strip() not in allowed
    ]


def _check_txns(a: Assessment, evidence: Evidence) -> list[Failure]:
    known = evidence.known_txn_ids()
    return [
        Failure(
            code="txn_unknown",
            detail=f"reasons[{i}] references {t!r}, not in this alert's evidence",
        )
        for i, r in enumerate(a.reasons)
        for t in r.txn_ids
        if t not in known
    ]


def _check_numbers(a: Assessment, evidence: Evidence, chunks: Sequence[Chunk]) -> list[Failure]:
    grounded = evidence.amounts()
    for text in [h.explanation for h in evidence.alert.hits] + [c.text for c in chunks]:
        grounded += extract_amounts(text)
    failures = []
    for where, text in _texts(a):
        for value in extract_amounts(text):
            if not any(abs(value - g) <= 0.01 * max(abs(g), 1.0) for g in grounded):
                failures.append(
                    Failure(
                        code="number_ungrounded",
                        detail=f"{where}: {value:,.2f} not found in evidence (+-1%)",
                    )
                )
    return failures


def _check_guilt(a: Assessment) -> list[Failure]:
    return [
        Failure(
            code="guilt_claim", detail=f"{where}: {m.group(0)!r} asserts guilt; use hedged language"
        )
        for where, text in _texts(a)
        if (m := _GUILT.search(text))
    ]


def _check_support(a: Assessment) -> list[Failure]:
    """Every claim links to evidence; a non-low risk level needs at least one claim."""
    failures = [
        Failure(
            code="claim_unsupported",
            detail=f"reasons[{i}] has neither txn_ids nor citations",
        )
        for i, r in enumerate(a.reasons)
        if not r.txn_ids and not r.citations
    ]
    if a.risk_level != "low" and not a.reasons:
        failures.append(
            Failure(code="claim_unsupported", detail=f"{a.risk_level} risk given without reasons")
        )
    return failures


def _check_high_risk(a: Assessment) -> list[Failure]:
    if a.risk_level != "high":
        return []
    if len(a.reasons) < 2 or any(not r.txn_ids for r in a.reasons):
        return [
            Failure(
                code="high_risk_unsupported",
                detail="high risk needs >= 2 reasons, each with txn_ids",
            )
        ]
    return []


def verify(
    raw: Assessment | dict[str, Any] | str | Any, evidence: Evidence, chunks: Sequence[Chunk]
) -> VerifyResult:
    """Run all checks on ``raw`` LLM output and return every failure found."""
    assessment, failures = parse_assessment(raw)
    if assessment is not None:
        failures = (
            _check_citations(assessment, chunks)
            + _check_txns(assessment, evidence)
            + _check_numbers(assessment, evidence, chunks)
            + _check_guilt(assessment)
            + _check_support(assessment)
            + _check_high_risk(assessment)
        )
    return VerifyResult(passed=not failures, failures=failures)
