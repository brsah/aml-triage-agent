"""PostgreSQL ``InvestigationStore``: investigations, approvals, alert status, audit trail."""

from __future__ import annotations

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from argus.database.orm import AlertRow, ApprovalRow, InvestigationRow
from argus.database.repositories import AuditRepository
from argus.database.session import unit_of_work
from argus.domain.models import APPROVAL_STATUS, Decision, InvestigationRecord, TriageResult


def _reasoning(result: TriageResult) -> str | None:
    if result.assessment is None:
        return None
    claims = "\n".join(f"- {r.claim}" for r in result.assessment.reasons)
    return f"{result.assessment.summary}\n{claims}".strip()


def _set_alert_status(s: Session, alert_id: str, status: str) -> None:
    s.execute(update(AlertRow).where(AlertRow.alert_id == alert_id).values(status=status))


class SqlInvestigationStore:
    """Every write runs in one transaction together with its audit event."""

    def __init__(self, factory: sessionmaker[Session]) -> None:
        self._factory = factory

    def create(self, investigation_id: str, alert_id: str, actor: str) -> None:
        """Insert a running investigation and mark the alert as investigating."""
        with unit_of_work(self._factory) as s:
            s.add(
                InvestigationRow(
                    investigation_id=investigation_id,
                    alert_id=alert_id,
                    status="running",
                    attempts=0,
                    started_by=actor,
                )
            )
            _set_alert_status(s, alert_id, "investigating")
            AuditRepository(s).append(
                actor,
                "investigation",
                {"event": "started", "investigation_id": investigation_id, "alert_id": alert_id},
            )

    def save_result(self, investigation_id: str, result: TriageResult) -> None:
        """Store the agent result at the approval pause."""
        a = result.assessment
        with unit_of_work(self._factory) as s:
            row = s.get_one(InvestigationRow, investigation_id)
            row.status = "awaiting_approval"
            row.reasoning = _reasoning(result)
            row.recommendation = a.recommendation if a else None
            row.confidence_score = a.confidence if a else None
            row.assessment = a.model_dump(mode="json") if a else None
            row.verification = result.verification.model_dump(mode="json")
            row.attempts = result.attempts
            row.metrics = result.metrics
            row.result = result.model_dump(mode="json")
            _set_alert_status(s, result.alert_id, "awaiting_approval")
            AuditRepository(s).append(
                "system:agent",
                "investigation",
                {
                    "event": "awaiting_approval",
                    "investigation_id": investigation_id,
                    "status": result.status,
                    "attempts": result.attempts,
                },
            )

    def save_decision(self, investigation_id: str, decision: Decision) -> None:
        """Insert the approval action, close the investigation, update the alert, audit it."""
        status = APPROVAL_STATUS[decision.action]
        with unit_of_work(self._factory) as s:
            count = s.scalar(
                select(func.count())
                .select_from(ApprovalRow)
                .where(ApprovalRow.investigation_id == investigation_id)
            )
            s.add(
                ApprovalRow(
                    approval_id=f"{investigation_id}-A{(count or 0) + 1}",
                    investigation_id=investigation_id,
                    analyst=decision.analyst,
                    decision=decision.action,
                    note=decision.note,
                    timestamp=decision.decided_at,
                )
            )
            row = s.get_one(InvestigationRow, investigation_id)
            row.status = status
            row.completed_at = decision.decided_at
            _set_alert_status(s, decision.alert_id, status)
            AuditRepository(s).append(
                decision.analyst,
                "approval",
                {
                    "investigation_id": investigation_id,
                    "alert_id": decision.alert_id,
                    "decision": decision.action,
                    "verification_status": decision.status,
                },
            )

    def fail(self, investigation_id: str, error: str) -> None:
        """Mark failed, reopen the alert, audit the error."""
        with unit_of_work(self._factory) as s:
            row = s.get_one(InvestigationRow, investigation_id)
            row.status = "failed"
            row.completed_at = func.now()
            _set_alert_status(s, row.alert_id, "open")
            AuditRepository(s).append(
                "system:agent",
                "investigation",
                {"event": "failed", "investigation_id": investigation_id, "error": error[:500]},
            )

    @staticmethod
    def _record(s: Session, row: InvestigationRow) -> InvestigationRecord:
        approvals = s.scalars(
            select(ApprovalRow)
            .where(ApprovalRow.investigation_id == row.investigation_id)
            .order_by(ApprovalRow.timestamp)
        ).all()
        result = TriageResult.model_validate(row.result) if row.result else None
        assessment = result.assessment if result else None
        metrics = row.metrics or {}
        decisions = [
            Decision(
                alert_id=row.alert_id,
                investigation_id=row.investigation_id,
                action=a.decision,  # CHECK constraint guarantees a valid action
                analyst=a.analyst,
                note=a.note,
                status=result.status if result else "unverified",
                risk_level=assessment.risk_level if assessment else None,
                recommendation=assessment.recommendation if assessment else None,
                guardrail_flags=result.guardrail_flags if result else {},
                prompt_version=str(metrics.get("prompt_version", "")),
                model=str(metrics.get("model", "")),
                decided_at=a.timestamp,
            )
            for a in approvals
        ]
        return InvestigationRecord(
            investigation_id=row.investigation_id,
            alert_id=row.alert_id,
            status=row.status,
            started_by=row.started_by,
            result=result,
            decisions=decisions,
            created_at=row.created_at,
            completed_at=row.completed_at,
        )

    def get(self, investigation_id: str) -> InvestigationRecord | None:
        """One investigation with its approvals, or None."""
        with self._factory() as s:
            row = s.get(InvestigationRow, investigation_id)
            return self._record(s, row) if row else None

    def latest_for_alert(self, alert_id: str) -> InvestigationRecord | None:
        """Most recent investigation of an alert."""
        with self._factory() as s:
            row = s.scalars(
                select(InvestigationRow)
                .where(InvestigationRow.alert_id == alert_id)
                .order_by(InvestigationRow.created_at.desc(), InvestigationRow.investigation_id)
                .limit(1)
            ).first()
            return self._record(s, row) if row else None

    def list(self, limit: int = 100, status: str | None = None) -> list[InvestigationRecord]:
        """Newest first, optionally filtered by status."""
        with self._factory() as s:
            stmt = select(InvestigationRow).order_by(InvestigationRow.created_at.desc())
            if status:
                stmt = stmt.where(InvestigationRow.status == status)
            return [self._record(s, r) for r in s.scalars(stmt.limit(limit)).all()]
