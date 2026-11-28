"""Deterministic risk assessment (graph node 7). Runs before the LLM and never uses labels.

Points add up to a 0-100 score: rule typologies, alert severity, amounts relative to the
reporting threshold, high-risk countries, prompt-injection attempts in memos, and the ML
risk score when the scorer has written one (Phase 5).
"""

from __future__ import annotations

from argus.config import Settings
from argus.domain.models import Evidence, RiskAssessment, RiskFactor, RiskLevel

RULE_POINTS = {
    "structuring": 20.0,
    "rapid_pass_through": 20.0,
    "fan_in": 15.0,
    "high_risk_geography": 25.0,
    "abnormal_velocity": 10.0,
    "dormant_account": 15.0,
}
SEVERITY_POINTS = {"low": 0.0, "medium": 10.0, "high": 20.0}


def _level(score: float) -> RiskLevel:
    return "high" if score >= 60 else "medium" if score >= 30 else "low"


def assess_risk(evidence: Evidence, s: Settings) -> RiskAssessment:
    """Score an alert from its rule hits and gathered evidence."""
    alert = evidence.alert
    factors = [
        RiskFactor(name=f"rule:{r}", detail=f"rule {r} fired", points=RULE_POINTS.get(r, 10.0))
        for r in alert.rule_ids
    ]
    factors.append(
        RiskFactor(
            name="severity",
            detail=f"alert severity {alert.severity}",
            points=SEVERITY_POINTS[alert.severity],
        )
    )
    multiple = alert.total_amount / s.structuring_threshold
    if multiple >= 1:
        factors.append(
            RiskFactor(
                name="amount",
                detail=f"flagged total is {multiple:.1f}x the reporting threshold",
                points=min(15.0, 3.0 * multiple),
            )
        )
    risky = {c.upper() for c in s.high_risk_countries}
    countries = sorted({t.country.upper() for t in evidence.transactions} & risky)
    if countries:
        factors.append(
            RiskFactor(
                name="geography",
                detail="counterparties in " + ", ".join(countries),
                points=10.0,
            )
        )
    if flags := evidence.injection_flags():
        factors.append(
            RiskFactor(
                name="memo_injection",
                detail=f"{len(flags)} memo(s) contain instruction-like text",
                points=5.0,
            )
        )
    if evidence.customer is not None and evidence.customer.risk_score is not None:
        ml = evidence.customer.risk_score
        factors.append(
            RiskFactor(name="ml_score", detail=f"model risk score {ml:.0f}/100", points=ml * 0.2)
        )
    score = round(min(100.0, sum(f.points for f in factors)), 1)
    return RiskAssessment(score=score, level=_level(score), factors=factors)
