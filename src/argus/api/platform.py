"""The set of ports the API depends on, plus an in-memory assembly for tests and demos."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from argus.agents.graph import TriageService
from argus.api.ratelimit import MemoryRateLimiter, RateLimiter
from argus.application.investigation_store import InMemoryInvestigationStore
from argus.application.memory_platform import (
    InMemoryAlertStore,
    InMemoryAuditSink,
    InMemoryConfigStore,
    InMemoryLedgerStore,
    InMemoryUserStore,
)
from argus.application.tools import Tools
from argus.application.usecases import InlineDispatcher, Investigator
from argus.config import Settings
from argus.domain.models import Alert
from argus.domain.ports import (
    AlertStore,
    AuditSink,
    ConfigStore,
    InvestigationDispatcher,
    InvestigationStore,
    LedgerStore,
    LLMClient,
    UserStore,
    VectorStore,
)


@dataclass
class Platform:
    """Everything the HTTP layer needs; built by ``bootstrap`` or ``in_memory_platform``."""

    settings: Settings
    service: TriageService
    tools: Tools
    llm: LLMClient
    alerts: AlertStore
    ledger: LedgerStore
    audit: AuditSink
    users: UserStore
    config: ConfigStore
    dispatcher: InvestigationDispatcher
    rate_limiter: RateLimiter
    ready: Callable[[], bool] = lambda: True
    scorer: Any = None  # argus.ml.scorer.RiskScorer when a trained model is available
    shadow: Any = None  # argus.ml.shadow.ShadowScorer when shadow mode is on
    closers: list[Callable[[], None]] = field(default_factory=list)

    @property
    def investigations(self) -> InvestigationStore:
        """The investigation store used by the service."""
        return self.service.store

    @property
    def index(self) -> VectorStore | None:
        """The regulation/policy vector store (None until documents are indexed)."""
        return self.tools.index

    def close(self) -> None:
        """Release pools and executors."""
        for close in self.closers:
            close()


def in_memory_platform(
    settings: Settings,
    llm: LLMClient,
    index: VectorStore | None = None,
    ledger: pd.DataFrame | None = None,
    accounts: pd.DataFrame | None = None,
    alerts: Sequence[Alert] = (),
    executor: Any = None,
    scorer: Any = None,
) -> Platform:
    """A fully working single-process platform with no external services.

    Investigations run synchronously unless an ``executor`` is given.
    """
    audit = InMemoryAuditSink()
    alert_store = InMemoryAlertStore(alerts)
    ledger_store = InMemoryLedgerStore(ledger, accounts)
    tools = Tools(ledger_store, index, settings)
    store = InMemoryInvestigationStore(on_status=alert_store.set_status, audit=audit)

    def lookup(alert_id: str) -> Alert | None:
        rec = alert_store.get(alert_id)
        return rec.alert if rec else None

    service = TriageService(tools, llm, settings, [], store=store, alert_lookup=lookup)
    return Platform(
        settings=settings,
        service=service,
        tools=tools,
        llm=llm,
        alerts=alert_store,
        ledger=ledger_store,
        audit=audit,
        users=InMemoryUserStore(),
        config=InMemoryConfigStore(),
        dispatcher=InlineDispatcher(Investigator(service), executor),
        rate_limiter=MemoryRateLimiter(),
        scorer=scorer,
    )
