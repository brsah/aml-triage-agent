"""Builds the explainable investigation report (graph node 10) from verified parts only."""

from __future__ import annotations

from collections.abc import Sequence

from argus.domain.models import (
    Assessment,
    Citation,
    EvidenceItem,
    InvestigationReport,
    RetrievedChunk,
    RiskAssessment,
)

EXCERPT_CHARS = 300


def build_report(
    alert_id: str,
    verified: bool,
    assessment: Assessment | None,
    risk: RiskAssessment,
    chunks: Sequence[RetrievedChunk],
) -> InvestigationReport:
    """Report with summary, risk, evidence, citations, confidence, and recommendation.

    Only citations that were actually retrieved are included. Without a parseable
    assessment the report keeps the deterministic risk and says so in the summary.
    """
    by_id = {c.citation: c for c in chunks}
    if assessment is None:
        return InvestigationReport(
            alert_id=alert_id,
            status="unverified",
            summary="The model did not produce a usable assessment; review the evidence directly.",
            risk_assessment=risk,
            llm_risk_level=None,
            supporting_evidence=[],
            regulation_citations=[],
            confidence_score=None,
            recommendation=None,
        )
    used = [c.strip().strip("[]").strip() for r in assessment.reasons for c in r.citations]
    cited = [by_id[c] for c in dict.fromkeys(used) if c in by_id]
    return InvestigationReport(
        alert_id=alert_id,
        status="verified" if verified else "unverified",
        summary=assessment.summary,
        risk_assessment=risk,
        llm_risk_level=assessment.risk_level,
        supporting_evidence=[
            EvidenceItem(
                claim=r.claim,
                txn_ids=r.txn_ids,
                citations=[c for c in r.citations if c.strip().strip("[]").strip() in by_id],
            )
            for r in assessment.reasons
        ],
        regulation_citations=[
            Citation(
                citation=c.citation,
                doc=c.doc,
                page=c.page,
                doc_type=c.doc_type,
                excerpt=c.text[:EXCERPT_CHARS],
            )
            for c in cited
        ],
        confidence_score=assessment.confidence,
        recommendation=assessment.recommendation,
    )
