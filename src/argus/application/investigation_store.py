"""In-memory ``InvestigationStore`` (tests, CLI, and single-process runs)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from argus.domain.models import APPROVAL_STATUS, Decision, InvestigationRecord, TriageResult
from argus.domain.ports import AuditSink


class InMemoryInvestigationStore:
    """Dict-backed investigations; insertion order gives "latest" per alert."""

    def __init__(
        self,
        on_status: Callable[[str, str], None] | None = None,
        audit: AuditSink | None = None,
    ) -> None:
        self._records: dict[str, InvestigationRecord] = {}
        self._on_status = on_status or (lambda _alert_id, _status: None)
        self._audit = audit

    def _log(self, actor: str, activity: str, details: dict[str, object]) -> None:
        if self._audit is not None:
            self._audit.append(actor, activity, details)

    def create(self, investigation_id: str, alert_id: str, actor: str) -> None:
        """Record a started investigation."""
        self._records[investigation_id] = InvestigationRecord(
            investigation_id=investigation_id,
            alert_id=alert_id,
            status="running",
            started_by=actor,
            created_at=datetime.now(UTC),
        )
        self._on_status(alert_id, "investigating")
        self._log(
            actor,
            "investigation",
            {"event": "started", "investigation_id": investigation_id, "alert_id": alert_id},
        )

    def save_result(self, investigation_id: str, result: TriageResult) -> None:
        """Store the result at the approval pause."""
        rec = self._records[investigation_id]
        self._records[investigation_id] = rec.model_copy(
            update={"result": result, "status": "awaiting_approval"}
        )
        self._on_status(rec.alert_id, "awaiting_approval")
        self._log(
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
        """Append a decision and close the investigation."""
        rec = self._records[investigation_id]
        self._records[investigation_id] = rec.model_copy(
            update={
                "decisions": [*rec.decisions, decision],
                "status": APPROVAL_STATUS[decision.action],
                "completed_at": decision.decided_at,
            }
        )
        self._on_status(rec.alert_id, APPROVAL_STATUS[decision.action])
        self._log(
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
        """Mark failed and reopen the alert."""
        rec = self._records[investigation_id]
        self._records[investigation_id] = rec.model_copy(
            update={"status": "failed", "completed_at": datetime.now(UTC)}
        )
        self._on_status(rec.alert_id, "open")
        self._log(
            "system:agent",
            "investigation",
            {"event": "failed", "investigation_id": investigation_id, "error": error[:500]},
        )

    def get(self, investigation_id: str) -> InvestigationRecord | None:
        """One investigation, or None."""
        return self._records.get(investigation_id)

    def latest_for_alert(self, alert_id: str) -> InvestigationRecord | None:
        """Most recently created investigation of the alert."""
        matches = [r for r in self._records.values() if r.alert_id == alert_id]
        return matches[-1] if matches else None

    def list(self, limit: int = 100, status: str | None = None) -> list[InvestigationRecord]:
        """Newest first, optionally filtered by status."""
        rows = [r for r in reversed(self._records.values()) if status in (None, r.status)]
        return rows[:limit]
