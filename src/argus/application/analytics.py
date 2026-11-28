"""Dashboard and analytics aggregates (SPEC Section 14), computed from stored records.

Definitions (also shown in the dashboard):
- open: open, investigating, awaiting_approval, pending_information.
- closed: approved, rejected, escalated.
- false-positive rate: decided alerts the reviewer did not escalate, over decided alerts
  (escalated alerts are the ones sent on for SAR consideration).
- model agreement: share of approve/reject decisions that approved the agent's
  recommendation (escalate and request_more_information are excluded).
- investigation time: investigation created -> human decision.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from statistics import mean

from pydantic import BaseModel

from argus.domain.models import AlertRecord, InvestigationRecord

OPEN = frozenset({"open", "investigating", "awaiting_approval", "pending_information"})
CLOSED = frozenset({"approved", "rejected", "escalated"})


class DashboardMetrics(BaseModel):
    """Headline numbers for the dashboard page."""

    total_alerts: int
    open_alerts: int
    closed_alerts: int
    status_counts: dict[str, int]
    severity_distribution: dict[str, int]
    risk_distribution: dict[str, int]
    top_rules: list[tuple[str, int]]
    avg_investigation_seconds: float | None
    false_positive_rate: float | None
    verified_rate: float | None
    model_agreement_rate: float | None


class DailyPoint(BaseModel):
    """One day of trend data."""

    day: date
    alerts: int
    high_severity_alerts: int
    decisions: int
    avg_risk_score: float | None
    avg_resolution_hours: float | None


class Trends(BaseModel):
    """Time series and per-analyst productivity for the analytics page."""

    days: list[DailyPoint]
    decisions_by_analyst: dict[str, int]
    decisions_by_action: dict[str, int]


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def _duration(inv: InvestigationRecord) -> float | None:
    if inv.completed_at is None or not inv.decisions:
        return None
    return (inv.completed_at - inv.created_at).total_seconds()


def dashboard(
    alerts: list[AlertRecord], investigations: list[InvestigationRecord]
) -> DashboardMetrics:
    """Headline metrics over the given records."""
    statuses = Counter(a.status for a in alerts)
    decided = [i for i in investigations if i.decisions]
    final = [i.decisions[-1] for i in decided]
    with_result = [i.result for i in investigations if i.result is not None]
    risk = Counter(r.report.risk_assessment.level for r in with_result if r.report is not None)
    durations = [d for i in decided if (d := _duration(i)) is not None]
    judged = [d for d in final if d.action in {"approve", "reject"}]
    rules = Counter(r for a in alerts for r in a.alert.rule_ids)
    return DashboardMetrics(
        total_alerts=len(alerts),
        open_alerts=sum(n for s, n in statuses.items() if s in OPEN),
        closed_alerts=sum(n for s, n in statuses.items() if s in CLOSED),
        status_counts=dict(statuses),
        severity_distribution=dict(Counter(a.alert.severity for a in alerts)),
        risk_distribution=dict(risk),
        top_rules=rules.most_common(6),
        avg_investigation_seconds=round(mean(durations), 1) if durations else None,
        false_positive_rate=_ratio(sum(d.action != "escalate" for d in final), len(final)),
        verified_rate=_ratio(sum(r.status == "verified" for r in with_result), len(with_result)),
        model_agreement_rate=_ratio(sum(d.action == "approve" for d in judged), len(judged)),
    )


def trends(
    alerts: list[AlertRecord],
    investigations: list[InvestigationRecord],
    days: int = 30,
    today: date | None = None,
) -> Trends:
    """Daily series for the last ``days`` days plus decision breakdowns."""
    end = today or datetime.now(UTC).date()
    window = [end - timedelta(days=d) for d in range(days - 1, -1, -1)]
    alert_days: dict[date, list[AlertRecord]] = defaultdict(list)
    for a in alerts:
        alert_days[a.created_at.date()].append(a)
    risk_days: dict[date, list[float]] = defaultdict(list)
    resolution: dict[date, list[float]] = defaultdict(list)
    decisions_on: Counter[date] = Counter()
    analysts: Counter[str] = Counter()
    actions: Counter[str] = Counter()
    for inv in investigations:
        if inv.result is not None and inv.result.report is not None:
            score = inv.result.report.risk_assessment.score
            risk_days[inv.created_at.date()].append(score)
        for d in inv.decisions:
            decisions_on[d.decided_at.date()] += 1
            analysts[d.analyst] += 1
            actions[d.action] += 1
        if (secs := _duration(inv)) is not None and inv.completed_at is not None:
            resolution[inv.completed_at.date()].append(secs / 3600)
    points = [
        DailyPoint(
            day=day,
            alerts=len(alert_days[day]),
            high_severity_alerts=sum(a.alert.severity == "high" for a in alert_days[day]),
            decisions=decisions_on[day],
            avg_risk_score=round(mean(risk_days[day]), 1) if risk_days[day] else None,
            avg_resolution_hours=round(mean(resolution[day]), 2) if resolution[day] else None,
        )
        for day in window
    ]
    return Trends(
        days=points, decisions_by_analyst=dict(analysts), decisions_by_action=dict(actions)
    )
