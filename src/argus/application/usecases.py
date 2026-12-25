"""Application use cases shared by the API, CLI, and worker. They talk only to ports."""

from __future__ import annotations

import logging
import time
from concurrent.futures import Executor
from typing import Any

import pandas as pd
from pydantic import TypeAdapter, ValidationError

from argus.config import Settings
from argus.domain.models import APPROVAL_STATUS, AuditEvent, Decision
from argus.domain.ports import AlertStore, AuditSink, ConfigStore, LedgerStore, UserStore
from argus.domain.rules import generate_alerts
from argus.monitoring import prometheus as prom

log = logging.getLogger(__name__)

# Settings an admin may change at runtime (rule thresholds only; never secrets or URLs).
CONFIGURABLE = (
    "structuring_threshold",
    "structuring_band",
    "structuring_min_count",
    "structuring_window_days",
    "passthrough_ratio",
    "passthrough_hours",
    "passthrough_min_amount",
    "fanin_min_senders",
    "fanin_window_days",
    "high_risk_countries",
    "geo_min_amount",
    "velocity_window_days",
    "velocity_baseline_days",
    "velocity_multiplier",
    "velocity_min_txns",
    "dormant_days",
    "dormant_reactivation_days",
    "dormant_min_amount",
    "severity_high_amount",
    "severity_medium_amount",
    "max_retries",
)


def effective_settings(base: Settings, overrides: dict[str, Any]) -> Settings:
    """Base settings with validated, allow-listed overrides applied."""
    update = {k: validate_override(k, v) for k, v in overrides.items() if k in CONFIGURABLE}
    return base.model_copy(update=update)


def validate_override(key: str, value: Any) -> Any:
    """Coerce ``value`` to the field's type; raises ValueError for unknown keys/bad values."""
    if key not in CONFIGURABLE:
        raise ValueError(f"{key} is not a configurable setting")
    annotation = Settings.model_fields[key].annotation
    if annotation is None:  # every configurable field is annotated
        raise ValueError(f"{key} has no type")
    try:
        coerced = TypeAdapter(annotation).validate_python(value)
    except ValidationError as exc:
        raise ValueError(f"invalid value for {key}: {exc.errors()[0]['msg']}") from exc
    if isinstance(coerced, int | float) and not isinstance(coerced, bool) and coerced < 0:
        raise ValueError(f"{key} must be >= 0")
    return coerced


def update_config(config: ConfigStore, audit: AuditSink, key: str, value: Any, actor: str) -> Any:
    """Validate, store, and audit one configuration change."""
    coerced = validate_override(key, value)
    previous = config.get_all().get(key)
    config.set(key, coerced, actor)
    audit.append(
        actor, "configuration_change", {"key": key, "previous": previous, "value": coerced}
    )
    return coerced


def generate_alerts_usecase(
    ledger: LedgerStore, alerts: AlertStore, audit: AuditSink, s: Settings, actor: str
) -> list[str]:
    """Run every rule over stored transactions, persist new alerts, audit each creation."""
    start = time.perf_counter()
    generated = generate_alerts(ledger.account_view(), s)
    new_ids = alerts.save_new(generated)
    by_id = {a.alert_id: a for a in generated}
    for alert_id in new_ids:
        alert = by_id[alert_id]
        audit.append(
            actor,
            "alert_creation",
            {"alert_id": alert_id, "rules": alert.rule_ids, "severity": alert.severity},
        )
        for rule in alert.rule_ids:
            prom.ALERTS_CREATED.labels(rule=rule).inc()
    prom.ALERT_GENERATION_LATENCY.observe(time.perf_counter() - start)
    return new_ids


def ingest_usecase(
    ledger: LedgerStore,
    audit: AuditSink,
    transactions: pd.DataFrame,
    customers: pd.DataFrame | None,
    actor: str,
) -> tuple[int, int]:
    """Ingest customers (optional) and ledger transactions; audit the batch."""
    n_acc = ledger.ingest_customers(customers) if customers is not None else 0
    n_tx = ledger.ingest_transactions(transactions)
    audit.append(
        actor,
        "transaction_ingest",
        {"received": len(transactions), "inserted": n_tx, "accounts": n_acc},
    )
    return n_acc, n_tx


class Investigator:
    """Runs one queued investigation; used by both the inline dispatcher and the worker."""

    def __init__(self, service: Any) -> None:
        self.service = service

    def run(self, investigation_id: str, alert_id: str, actor: str) -> str:
        """Run the agent to the approval pause; on a crash mark the investigation failed.

        Returns the final status (``verified``/``unverified``/``failed``).
        """
        prom.INVESTIGATIONS_IN_PROGRESS.inc()
        try:
            result = self.service.triage(alert_id, investigation_id, actor, create=False)
        except Exception as exc:
            prom.INVESTIGATION_FAILURES.inc()
            log.exception("investigation %s failed", investigation_id)
            self.service.store.fail(investigation_id, f"{type(exc).__name__}: {exc}")
            return "failed"
        finally:
            prom.INVESTIGATIONS_IN_PROGRESS.dec()
        prom.record_investigation(result.metrics, result.status)
        return str(result.status)


class InlineDispatcher:
    """Runs investigations in this process: on ``executor`` threads, or synchronously."""

    def __init__(self, investigator: Investigator, executor: Executor | None = None) -> None:
        self._investigator = investigator
        self._executor = executor

    def dispatch(self, investigation_id: str, alert_id: str, actor: str) -> None:
        """Schedule (or, without an executor, run) the investigation."""
        if self._executor is None:
            self._investigator.run(investigation_id, alert_id, actor)
        else:
            self._executor.submit(self._investigator.run, investigation_id, alert_id, actor)


def observe_decision(decision: Decision, paused_at: Any) -> None:
    """Export the approval time (pause -> human decision) to Prometheus."""
    if paused_at is not None:
        waited = (decision.decided_at - paused_at).total_seconds()
        prom.APPROVAL_TIME.labels(decision=decision.action).observe(max(waited, 0.0))


FINAL_STATUSES = frozenset(APPROVAL_STATUS.values())


def score_customers(
    ledger: LedgerStore,
    scorer: Any,
    audit: AuditSink,
    s: Settings,
    actor: str,
    shadow: Any = None,
) -> dict[str, float]:
    """Score every account with the trained model and store one score per customer.

    A customer with several accounts gets the highest account score. A ``shadow`` candidate
    runs only after the live scores are stored and audited; it just logs a comparison.
    """
    from argus.ml.features import build_features

    accounts = ledger.accounts()
    view = ledger.account_view()
    feats = build_features(view, accounts, s.high_risk_countries, s.structuring_threshold)
    by_account = scorer.score(feats)
    owner = accounts.set_index("account_id")["customer_id"]
    by_customer = by_account.groupby(owner.reindex(by_account.index).to_numpy()).max()
    scores = {str(c): float(v) for c, v in by_customer.items()}
    updated = ledger.set_risk_scores(scores)
    audit.append(
        actor,
        "model_scoring",
        {"model_version": scorer.meta.version, "customers_scored": updated},
    )
    if shadow is not None:
        from argus.ml.shadow import log_shadow

        log_shadow(shadow, scorer.meta.version, dict(scores), feats, view, accounts)
    return scores


def shadow_comparison(ledger: LedgerStore, scorer: Any, shadow: Any, s: Settings) -> pd.DataFrame:
    """Live and candidate score per customer, largest disagreement first. Stores nothing."""
    from argus.ml.features import build_features
    from argus.ml.shadow import by_customer

    accounts, view = ledger.accounts(), ledger.account_view()
    feats = build_features(view, accounts, s.high_risk_countries, s.structuring_threshold)
    table = pd.DataFrame(
        {
            "live": by_customer(scorer.score(feats), accounts),
            "shadow": by_customer(shadow.score(feats, view), accounts),
        }
    ).rename_axis("customer_id")
    table["difference"] = (table["shadow"] - table["live"]).round(2)
    return table.sort_values("difference", key=lambda d: d.abs(), ascending=False, kind="stable")


def ensure_admin(
    users: UserStore, audit: AuditSink, username: str, password_hash: str, actor: str
) -> bool:
    """Create the first admin only while the platform has no users; returns True if created.

    Safe to run on every deployment: once any user exists it changes nothing.
    """
    if users.list():
        return False
    users.create(username, "admin", password_hash)
    audit.append(
        actor,
        "configuration_change",
        {"event": "user_created", "username": username, "role": "admin", "via": "bootstrap"},
    )
    return True


def ensure_demo_user(
    users: UserStore, audit: AuditSink, username: str, password_hash: str, actor: str
) -> bool:
    """Create the public demo account as a read-only ``auditor``; returns True if created.

    Visitors can browse alerts, investigations and the audit trail but cannot start
    investigations or record decisions. An existing user of that name is never changed.
    """
    if users.get(username) is not None:
        return False
    users.create(username, "auditor", password_hash)
    audit.append(
        actor,
        "configuration_change",
        {"event": "user_created", "username": username, "role": "auditor", "via": "demo-seed"},
    )
    return True


def audit_for_demo(events: list[AuditEvent], demo_username: str) -> list[AuditEvent]:
    """Audit events as shown to the public demo account, without visitors' personal data.

    Client addresses are removed. Login names other than the demo account's own are hidden,
    because a failed login records whatever the visitor typed.
    """
    return [
        e.model_copy(
            update={
                "actor": "hidden"
                if e.activity == "login" and e.actor != demo_username
                else e.actor,
                "details": {k: v for k, v in e.details.items() if k != "ip"},
            }
        )
        for e in events
    ]


def demo_alerts_to_investigate(
    open_alert_ids: list[str], investigated: int, target: int
) -> list[str]:
    """Highest-priority open alerts still needed to reach ``target`` demo investigations.

    ``open_alert_ids`` is ordered by priority; already-investigated alerts count towards the
    target, so re-running the seed never repeats LLM work.
    """
    return open_alert_ids[: max(0, target - investigated)]
