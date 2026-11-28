"""Pydantic models shared across the project."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Direction = Literal["in", "out"]
RiskLevel = Literal["low", "medium", "high"]
Severity = Literal["low", "medium", "high"]
DocType = Literal["regulation", "policy"]
Recommendation = Literal["close", "monitor", "escalate"]
ApprovalAction = Literal["approve", "reject", "escalate", "request_more_information"]
APPROVAL_STATUS: dict[str, str] = {
    "approve": "approved",
    "reject": "rejected",
    "escalate": "escalated",
    "request_more_information": "pending_information",
}
FailureCode = Literal[
    "schema_invalid",
    "claim_unsupported",
    "citation_missing",
    "txn_unknown",
    "number_ungrounded",
    "guilt_claim",
    "high_risk_unsupported",
    "llm_error",
]


class Transaction(BaseModel):
    """One transaction seen from the account holder's side. Never carries labels."""

    model_config = ConfigDict(extra="ignore")

    txn_id: str
    timestamp: datetime
    account_id: str
    counterparty: str
    direction: Direction
    amount: float
    channel: str
    memo: str = ""


class RuleHit(BaseModel):
    """Output of one rule for one account."""

    rule_id: str
    account_id: str
    txn_ids: list[str]
    explanation: str
    total_amount: float


class Alert(BaseModel):
    """One alert per account; created only by rules."""

    alert_id: str
    account_id: str
    rule_ids: list[str]
    hits: list[RuleHit]
    total_amount: float
    priority: float
    severity: Severity = "low"

    @property
    def txn_ids(self) -> list[str]:
        """All flagged transaction ids across hits, de-duplicated, in order."""
        return list(dict.fromkeys(t for h in self.hits for t in h.txn_ids))


class AccountSummary(BaseModel):
    """Aggregate view of an account."""

    account_id: str
    customer_name: str
    n_transactions: int
    total_in: float
    total_out: float
    first_seen: datetime
    last_seen: datetime
    active_days: int
    n_cash_deposits: int


class CustomerProfile(BaseModel):
    """Know-your-customer view of the account owner (no labels, no ML features)."""

    customer_id: str
    name: str
    country: str
    occupation: str | None = None
    account_opened_at: datetime | None = None
    risk_score: float | None = Field(default=None, ge=0, le=100)


class TransactionView(BaseModel):
    """Transaction as returned by tools: memo wrapped as untrusted, injection flags attached."""

    txn_id: str
    timestamp: datetime
    counterparty: str
    direction: Direction
    amount: float
    channel: str
    memo: str
    country: str = "US"
    injection_flags: list[str] = Field(default_factory=list)


class Counterparty(BaseModel):
    """Aggregated flows with one counterparty."""

    counterparty: str
    direction: Direction
    n_transactions: int
    total_amount: float


class Chunk(BaseModel):
    """A piece of a regulatory document."""

    chunk_id: str
    doc: str
    page: int
    text: str
    doc_type: DocType = "regulation"

    @property
    def citation(self) -> str:
        """Citation id in the form ``doc:page:chunk_id``."""
        return f"{self.doc}:{self.page}:{self.chunk_id}"


class RetrievedChunk(Chunk):
    """A chunk with its similarity score."""

    score: float


class RetrievalResult(BaseModel):
    """Result of a retrieval; ``no_answer`` when the best score is below threshold."""

    query: str
    chunks: list[RetrievedChunk]
    no_answer: bool


class Evidence(BaseModel):
    """Everything the agent gathered for one alert via read-only tools."""

    alert: Alert
    summary: AccountSummary | None = None
    customer: CustomerProfile | None = None
    transactions: list[TransactionView] = Field(default_factory=list)
    counterparties: list[Counterparty] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)

    def known_txn_ids(self) -> set[str]:
        """Transaction ids the assessment may reference."""
        return set(self.alert.txn_ids) | {t.txn_id for t in self.transactions}

    def amounts(self) -> list[float]:
        """Every amount or total present in the evidence."""
        values = [self.alert.total_amount] + [h.total_amount for h in self.alert.hits]
        values += [t.amount for t in self.transactions]
        values += [c.total_amount for c in self.counterparties]
        if self.summary is not None:
            values += [self.summary.total_in, self.summary.total_out]
        return values

    def injection_flags(self) -> dict[str, list[str]]:
        """Injection flags per transaction id (only flagged transactions)."""
        return {t.txn_id: t.injection_flags for t in self.transactions if t.injection_flags}


class Reason(BaseModel):
    """One claim in an assessment with its supporting references."""

    claim: str
    txn_ids: list[str] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)


class Assessment(BaseModel):
    """The JSON the LLM must produce."""

    risk_level: RiskLevel
    summary: str
    reasons: list[Reason]
    recommendation: Recommendation
    confidence: float = Field(ge=0.0, le=1.0)


class Failure(BaseModel):
    """One verifier failure."""

    code: FailureCode
    detail: str


class VerifyResult(BaseModel):
    """Verifier output; lists all failures, not just the first."""

    passed: bool
    failures: list[Failure] = Field(default_factory=list)


class RiskFactor(BaseModel):
    """One deterministic contributor to the risk score."""

    name: str
    detail: str
    points: float


class RiskAssessment(BaseModel):
    """Deterministic, rule-and-score based risk (computed before the LLM runs)."""

    score: float = Field(ge=0, le=100)
    level: RiskLevel
    factors: list[RiskFactor]


class EvidenceItem(BaseModel):
    """A claim with the transactions and sources that support it."""

    claim: str
    txn_ids: list[str]
    citations: list[str]


class Citation(BaseModel):
    """A regulation/policy source the recommendation relies on (always retrieved)."""

    citation: str
    doc: str
    page: int
    doc_type: DocType
    excerpt: str


class InvestigationReport(BaseModel):
    """The agent's explainable output (SPEC Section 8), built only from verified parts."""

    alert_id: str
    status: Literal["verified", "unverified"]
    summary: str
    risk_assessment: RiskAssessment
    llm_risk_level: RiskLevel | None
    supporting_evidence: list[EvidenceItem]
    regulation_citations: list[Citation]
    confidence_score: float | None
    recommendation: Recommendation | None


class ApprovalInput(BaseModel):
    """Human input used to resume the graph."""

    action: ApprovalAction
    note: str = Field(default="", max_length=4000)
    analyst: str = "unknown"


class Decision(BaseModel):
    """A finalized human decision on an investigation (the only way a case is decided)."""

    alert_id: str
    investigation_id: str = ""
    action: ApprovalAction
    analyst: str = "unknown"
    note: str
    status: Literal["verified", "unverified"]
    risk_level: RiskLevel | None
    recommendation: Recommendation | None
    guardrail_flags: dict[str, list[str]]
    prompt_version: str
    model: str
    decided_at: datetime


class TriageResult(BaseModel):
    """What the analyst sees at the approval pause."""

    alert_id: str
    investigation_id: str = ""
    status: Literal["verified", "unverified"]
    assessment: Assessment | None
    raw_output: str
    verification: VerifyResult
    attempts: int
    guardrail_flags: dict[str, list[str]]
    evidence_errors: list[str]
    citations: list[str]
    metrics: dict[str, Any]
    report: InvestigationReport | None = None


class InvestigationRecord(BaseModel):
    """Persisted investigation state as seen by the API."""

    investigation_id: str
    alert_id: str
    status: str
    started_by: str = "system"
    result: TriageResult | None = None
    decisions: list[Decision] = Field(default_factory=list)
    created_at: datetime
    completed_at: datetime | None = None


class AskResponse(BaseModel):
    """Cited answer over the regulations; citations are always a subset of retrieved chunks."""

    question: str
    answer: str
    citations: list[str]
    unverified_citations: list[str] = Field(default_factory=list)
    no_answer: bool
    chunks: list[RetrievedChunk] = Field(default_factory=list)


class AlertRecord(BaseModel):
    """A stored alert with its workflow status."""

    alert: Alert
    status: str
    created_at: datetime


class UserAccount(BaseModel):
    """A platform user (the password hash never leaves the auth layer)."""

    username: str
    role: str
    is_active: bool = True
    password_hash: str = Field(default="", repr=False, exclude=True)
    created_at: datetime | None = None


class AuditEvent(BaseModel):
    """One immutable audit record."""

    event_id: int
    actor: str
    activity: str
    timestamp: datetime
    details: dict[str, Any] = Field(default_factory=dict)
