"""HTTP request/response models. Inputs are strictly validated (OWASP input validation)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from argus.auth.rbac import Role
from argus.domain.models import Alert, ApprovalAction, InvestigationRecord

Identifier = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:\-]{0,63}$", strip_whitespace=True)
]
Country = Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]


class Strict(BaseModel):
    """Reject unknown fields so typos and smuggled attributes fail loudly."""

    model_config = ConfigDict(extra="forbid")


class TransactionIn(Strict):
    """One ledger entry (SPEC Section 3)."""

    transaction_id: Identifier
    sender_account: Identifier
    receiver_account: Identifier
    amount: Decimal = Field(gt=0, le=Decimal("1e12"), max_digits=18, decimal_places=2)
    currency: Currency = "USD"
    country: Country = "US"
    timestamp: datetime
    channel: Annotated[str, StringConstraints(pattern=r"^[a-z_]{2,20}$")] = "wire"
    memo: str = Field(default="", max_length=1000)


class CustomerIn(Strict):
    """A customer and the internal account they own."""

    account_id: Identifier
    customer_id: Identifier
    name: str = Field(min_length=1, max_length=200)
    country: Country = "US"
    occupation: str | None = Field(default=None, max_length=100)
    opened_at: datetime


class IngestRequest(Strict):
    """A batch of transactions (and optionally new customers)."""

    transactions: list[TransactionIn] = Field(min_length=1)
    customers: list[CustomerIn] = Field(default_factory=list)


class IngestResponse(BaseModel):
    """How much of the batch was new."""

    received: int
    inserted: int
    accounts_inserted: int


class GenerateAlertsResponse(BaseModel):
    """Ids of alerts created by this run."""

    created: list[str]


class AlertOut(Alert):
    """Alert plus workflow status."""

    status: str
    created_at: datetime


class AlertDetail(AlertOut):
    """Alert with its latest investigation."""

    latest_investigation: InvestigationRecord | None


class StartInvestigationRequest(Strict):
    """Start an agent investigation of a rule-generated alert."""

    alert_id: Identifier


class StartInvestigationResponse(BaseModel):
    """The investigation was accepted (it runs in the background)."""

    investigation_id: str
    alert_id: str
    status: str


class ApprovalRequest(Strict):
    """A human action on an investigation awaiting approval."""

    investigation_id: Identifier
    decision: ApprovalAction
    note: str = Field(default="", max_length=4000)


class TokenResponse(BaseModel):
    """OAuth2 bearer token response."""

    access_token: str
    token_type: str = "bearer"
    expires_in: int
    role: Role


class UserOut(BaseModel):
    """A user without credentials."""

    username: str
    role: str
    is_active: bool
    created_at: datetime | None


class UserCreate(Strict):
    """Create a user (admin only)."""

    username: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9._-]{2,63}$")]
    password: str = Field(min_length=12, max_length=256)
    role: Role


class ConfigUpdate(Strict):
    """Change one allow-listed setting."""

    key: Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,64}$")]
    value: Any


class AskIn(Strict):
    """Question for cited Q&A."""

    question: str = Field(min_length=3, max_length=500)
