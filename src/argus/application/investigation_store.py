"""In-memory ``InvestigationStore`` (tests, CLI, and single-process runs)."""

from __future__ import annotations

from datetime import UTC, datetime

from argus.domain.models import APPROVAL_STATUS, Decision, InvestigationRecord, TriageResult


class InMemoryInvestigationStore:
    """Dict-backed investigations; insertion order gives "latest" per alert."""

    def __init__(self) -> None:
        self._records: dict[str, InvestigationRecord] = {}

    def create(self, investigation_id: str, alert_id: str, actor: str) -> None:
        """Record a started investigation."""
        self._records[investigation_id] = InvestigationRecord(
            investigation_id=investigation_id,
            alert_id=alert_id,
            status="running",
            created_at=datetime.now(UTC),
        )

    def save_result(self, investigation_id: str, result: TriageResult) -> None:
        """Store the result at the approval pause."""
        rec = self._records[investigation_id]
        self._records[investigation_id] = rec.model_copy(
            update={"result": result, "status": "awaiting_approval"}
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

    def get(self, investigation_id: str) -> InvestigationRecord | None:
        """One investigation, or None."""
        return self._records.get(investigation_id)

    def latest_for_alert(self, alert_id: str) -> InvestigationRecord | None:
        """Most recently created investigation of the alert."""
        matches = [r for r in self._records.values() if r.alert_id == alert_id]
        return matches[-1] if matches else None

    def list(self, limit: int = 100) -> list[InvestigationRecord]:
        """Newest first."""
        return list(reversed(self._records.values()))[:limit]
