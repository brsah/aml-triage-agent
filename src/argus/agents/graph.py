"""LangGraph investigation workflow (SPEC Section 6): twelve independently testable nodes.

load_alert -> gather_customer_history -> retrieve_related_transactions -> search_regulations
-> search_policies -> gather_evidence -> risk_assessment -> llm_reasoning -> verify
-> (llm_reasoning again, at most ``max_retries`` times | recommendation) -> human_approval
-> final_decision

Graph state holds plain JSON dicts so any checkpointer (in-memory or PostgreSQL) can store
it without deserialising arbitrary classes. The LLM never finalises: ``final_decision`` runs
only after a human resumes the ``human_approval`` interrupt.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any, Protocol, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from argus.agents.prompts import (
    PROMPT_VERSION,
    assessment_schema,
    build_assess_messages,
    shown_transactions,
)
from argus.application.investigation_store import InMemoryInvestigationStore
from argus.application.tools import ToolError, Tools
from argus.config import Settings
from argus.domain.models import (
    APPROVAL_STATUS,
    AccountSummary,
    Alert,
    ApprovalInput,
    Assessment,
    Counterparty,
    CustomerProfile,
    Decision,
    Evidence,
    Failure,
    InvestigationReport,
    RetrievedChunk,
    RiskAssessment,
    TransactionView,
    TriageResult,
    VerifyResult,
)
from argus.domain.ports import InvestigationStore, LLMClient
from argus.domain.report import build_report
from argus.domain.risk import assess_risk
from argus.domain.verifier import parse_assessment, verify
from argus.monitoring.run_metrics import RunMetrics, add_latency, append_jsonl
from argus.monitoring.tracing import tracer

RULE_QUERIES = {
    "structuring": "structuring multiple cash deposits below the currency transaction report "
    "threshold to evade reporting",
    "rapid_pass_through": "funds received and quickly wired out to other accounts, money mule "
    "pass-through red flags",
    "fan_in": "many incoming transfers or deposits from unrelated senders into one account, "
    "funnel account and money mule red flags",
    "high_risk_geography": "transfers involving sanctioned or high-risk jurisdictions, "
    "enhanced due diligence for foreign counterparties",
    "abnormal_velocity": "sudden large increase in the number or frequency of transactions "
    "inconsistent with the customer's normal activity",
    "dormant_account": "dormant or inactive account suddenly used for large transfers",
}
NODE_ORDER = (
    "load_alert",
    "gather_customer_history",
    "retrieve_related_transactions",
    "search_regulations",
    "search_policies",
    "gather_evidence",
    "risk_assessment",
    "llm_reasoning",
    "verify",
    "recommendation",
    "human_approval",
    "final_decision",
)


class InvestigationState(TypedDict, total=False):
    """Graph state (all values are JSON-compatible)."""

    investigation_id: str
    alert: dict[str, Any]
    summary: dict[str, Any] | None
    customer: dict[str, Any] | None
    transactions: list[dict[str, Any]]
    counterparties: list[dict[str, Any]]
    regulation_chunks: list[dict[str, Any]]
    policy_chunks: list[dict[str, Any]]
    errors: list[str]
    evidence: dict[str, Any]
    chunks: list[dict[str, Any]]
    risk: dict[str, Any]
    raw_output: str
    llm_error: str | None
    assessment: dict[str, Any] | None
    verification: dict[str, Any]
    attempts: int
    status: str
    report: dict[str, Any] | None
    decision: dict[str, Any] | None
    metrics: dict[str, Any]


TriageState = InvestigationState  # v1 name


class NotPausedError(RuntimeError):
    """Raised when a decision is submitted for a run that is not awaiting approval."""


class Node(Protocol):
    """A graph node: takes the state, returns a partial update."""

    def __call__(self, state: InvestigationState) -> dict[str, Any]: ...


def _timed(name: str, fn: Node) -> Node:
    """Wrap a node so its wall time is added to ``metrics.node_latency_ms[name]``."""

    def wrapper(state: InvestigationState) -> dict[str, Any]:
        start = time.perf_counter()
        with tracer().start_as_current_span(
            f"node.{name}",
            attributes={"argus.investigation_id": state.get("investigation_id", "")},
        ):
            update = fn(state)
        ms = (time.perf_counter() - start) * 1000
        update["metrics"] = add_latency(update.get("metrics", state["metrics"]), name, ms)
        return update

    return wrapper


def _safe[T](errors: list[str], name: str, call: Callable[[], T], default: T) -> T:
    """Run a tool call; on failure record a structured error and return ``default``."""
    try:
        return call()
    except ToolError as exc:
        errors.append(f"{name}: {exc.code}: {exc.message}")
    except Exception as exc:  # unexpected tool failure must not crash the run
        errors.append(f"{name}: tool_failed: {type(exc).__name__}: {exc}")
    return default


def _dump(model: Any) -> Any:
    return None if model is None else model.model_dump(mode="json")


class InvestigationNodes:
    """The twelve workflow nodes. Each method maps a state to a partial update."""

    def __init__(self, tools: Tools, llm: LLMClient, settings: Settings) -> None:
        self.tools = tools
        self.llm = llm
        self.settings = settings

    # 1
    def load_alert(self, state: InvestigationState) -> dict[str, Any]:
        """Validate the rule-generated alert; an alert without rule hits is refused."""
        alert = Alert.model_validate(state["alert"])
        if not alert.hits:
            raise ValueError(f"{alert.alert_id} has no rule hits; only rules create alerts")
        return {"alert": alert.model_dump(mode="json"), "errors": []}

    # 2
    def gather_customer_history(self, state: InvestigationState) -> dict[str, Any]:
        """Account summary and KYC profile of the account owner."""
        acc = state["alert"]["account_id"]
        errors = list(state.get("errors", []))
        summary: AccountSummary | None = _safe(
            errors, "get_account_summary", lambda: self.tools.get_account_summary(acc), None
        )
        profile: CustomerProfile | None = _safe(
            errors, "get_customer_profile", lambda: self.tools.get_customer_profile(acc), None
        )
        return {"summary": _dump(summary), "customer": _dump(profile), "errors": errors}

    # 3
    def retrieve_related_transactions(self, state: InvestigationState) -> dict[str, Any]:
        """Recent transactions (memos wrapped as untrusted) and top counterparties."""
        alert = Alert.model_validate(state["alert"])
        acc, days, rows = alert.account_id, self.settings.evidence_days, self.settings.max_tool_rows
        errors = list(state.get("errors", []))
        txns: list[TransactionView] = _safe(
            errors, "get_transactions", lambda: self.tools.get_transactions(acc, days, rows), []
        )
        cps: list[Counterparty] = _safe(
            errors, "get_counterparties", lambda: self.tools.get_counterparties(acc), []
        )
        missing = set(alert.txn_ids) - {t.txn_id for t in txns}
        if txns and missing:
            errors.append(f"get_transactions: {len(missing)} flagged transactions not returned")
        return {
            "transactions": [_dump(t) for t in txns],
            "counterparties": [_dump(c) for c in cps],
            "errors": errors,
        }

    def _search(
        self, state: InvestigationState, doc_type: str, k: int, tool: str
    ) -> tuple[list[dict[str, Any]], list[str]]:
        errors = list(state.get("errors", []))
        best: dict[str, RetrievedChunk] = {}
        for rule in state["alert"]["rule_ids"]:
            query = RULE_QUERIES.get(rule, rule)
            res = _safe(
                errors,
                tool,
                lambda q=query: self.tools.search_regulations(q, k, doc_type),  # type: ignore[misc]
                None,
            )
            if res is None or res.no_answer:
                continue
            for c in res.chunks:
                if c.chunk_id not in best or c.score > best[c.chunk_id].score:
                    best[c.chunk_id] = c
        chunks = sorted(best.values(), key=lambda c: -c.score)[:k]
        return [c.model_dump() for c in chunks], errors

    # 4
    def search_regulations(self, state: InvestigationState) -> dict[str, Any]:
        """RAG over public regulations, one query per triggered rule."""
        chunks, errors = self._search(
            state, "regulation", self.settings.retrieve_k, "search_regulations"
        )
        return {"regulation_chunks": chunks, "errors": errors}

    # 5
    def search_policies(self, state: InvestigationState) -> dict[str, Any]:
        """RAG over internal policy documents, one query per triggered rule."""
        chunks, errors = self._search(state, "policy", self.settings.policy_k, "search_policies")
        return {"policy_chunks": chunks, "errors": errors}

    # 6
    def gather_evidence(self, state: InvestigationState) -> dict[str, Any]:
        """Assemble the evidence bundle and the citable sources for the LLM and verifier."""
        evidence = Evidence(
            alert=Alert.model_validate(state["alert"]),
            summary=state.get("summary"),
            customer=state.get("customer"),
            transactions=state.get("transactions", []),
            counterparties=state.get("counterparties", []),
            errors=list(state.get("errors", [])),
        )
        chunks = list(state.get("regulation_chunks", [])) + list(state.get("policy_chunks", []))
        return {"evidence": evidence.model_dump(mode="json"), "chunks": chunks}

    # 7
    def risk_assessment(self, state: InvestigationState) -> dict[str, Any]:
        """Deterministic risk score from rules, amounts, geography, memos, and ML score."""
        evidence = Evidence.model_validate(state["evidence"])
        return {"risk": assess_risk(evidence, self.settings).model_dump()}

    # 8
    def llm_reasoning(self, state: InvestigationState) -> dict[str, Any]:
        """Ask the LLM for a JSON assessment (with the previous failures on retry)."""
        evidence = Evidence.model_validate(state["evidence"])
        chunks = [RetrievedChunk.model_validate(c) for c in state["chunks"]]
        risk = RiskAssessment.model_validate(state["risk"]) if state.get("risk") else None
        attempts = state.get("attempts", 0)
        failures = None
        if attempts:
            failures = [Failure.model_validate(f) for f in state["verification"]["failures"]]
        previous = state.get("raw_output") if attempts else None
        messages = build_assess_messages(evidence, chunks, self.settings, previous, failures, risk)
        metrics = dict(state["metrics"])
        metrics["llm_calls"] = metrics.get("llm_calls", 0) + 1
        try:
            shown = [t.txn_id for t in shown_transactions(evidence, self.settings)]
            schema = assessment_schema([c.citation for c in chunks], evidence.alert.txn_ids + shown)
            res = self.llm.generate(messages, json_schema=schema)
        except Exception as exc:  # timeouts, connection errors: a failed attempt, not a crash
            return {
                "raw_output": "",
                "llm_error": f"{type(exc).__name__}: {exc}",
                "attempts": attempts + 1,
                "metrics": metrics,
            }
        metrics["prompt_tokens"] = metrics.get("prompt_tokens", 0) + res.prompt_tokens
        metrics["completion_tokens"] = metrics.get("completion_tokens", 0) + res.completion_tokens
        metrics["llm_latency_ms"] = round(metrics.get("llm_latency_ms", 0.0) + res.latency_ms, 3)
        return {
            "raw_output": res.text,
            "llm_error": None,
            "attempts": attempts + 1,
            "metrics": metrics,
        }

    # 9
    def verify(self, state: InvestigationState) -> dict[str, Any]:
        """Deterministic hallucination checks; decides retry, verified, or unverified."""
        evidence = Evidence.model_validate(state["evidence"])
        chunks = [RetrievedChunk.model_validate(c) for c in state["chunks"]]
        attempts = state["attempts"]
        if state.get("llm_error"):
            failure = Failure(code="llm_error", detail=str(state["llm_error"]))
            result = VerifyResult(passed=False, failures=[failure])
            assessment = None
        else:
            result = verify(state["raw_output"], evidence, chunks)
            assessment = parse_assessment(state["raw_output"])[0]
        metrics = dict(state["metrics"])
        counts = dict(metrics.get("verifier_failures", {}))
        for f in result.failures:
            counts[f.code] = counts.get(f.code, 0) + 1
        metrics["verifier_failures"] = counts
        if attempts == 1:
            metrics["first_attempt_passed"] = result.passed
        metrics["attempts"], metrics["retries"] = attempts, attempts - 1
        if result.passed:
            status = "verified"
        elif attempts > self.settings.max_retries:
            status = "unverified"
        else:
            status = "retrying"
        metrics["final_status"] = status
        return {
            "verification": result.model_dump(),
            "assessment": assessment.model_dump() if assessment else None,
            "status": status,
            "metrics": metrics,
        }

    # 10
    def recommendation(self, state: InvestigationState) -> dict[str, Any]:
        """Explainable report built only from verified/retrieved parts."""
        raw = state.get("assessment")
        report = build_report(
            state["alert"]["alert_id"],
            state["status"] == "verified",
            Assessment.model_validate(raw) if raw else None,
            RiskAssessment.model_validate(state["risk"]),
            [RetrievedChunk.model_validate(c) for c in state["chunks"]],
        )
        return {"report": report.model_dump(mode="json")}

    # 11
    def human_approval(self, state: InvestigationState) -> dict[str, Any]:
        """Pause for the analyst. No side effects before interrupt(): the node re-runs on resume."""
        value = interrupt(_payload(state))
        return {"decision": ApprovalInput.model_validate(value).model_dump()}

    # 12
    def final_decision(self, state: InvestigationState) -> dict[str, Any]:
        """Record the human decision with provenance (never reachable without approval)."""
        if not state.get("decision"):
            raise NotPausedError("cannot finalize without human approval")
        approval = ApprovalInput.model_validate(state["decision"])
        assessment = state.get("assessment") or {}
        decision = Decision(
            alert_id=state["alert"]["alert_id"],
            investigation_id=state.get("investigation_id", ""),
            action=approval.action,
            analyst=approval.analyst,
            note=approval.note,
            status="verified" if state["status"] == "verified" else "unverified",
            risk_level=assessment.get("risk_level"),
            recommendation=assessment.get("recommendation"),
            guardrail_flags=Evidence.model_validate(state["evidence"]).injection_flags(),
            prompt_version=PROMPT_VERSION,
            model=self.llm.model_name,
            decided_at=datetime.now(UTC),
        )
        append_jsonl(self.settings.runs_dir / "decisions.jsonl", decision)
        return {"decision": decision.model_dump(mode="json")}

    @staticmethod
    def route_after_verify(state: InvestigationState) -> str:
        """Retry the LLM while retries remain, else build the report."""
        return "llm_reasoning" if state["status"] == "retrying" else "recommendation"


def build_graph(tools: Tools, llm: LLMClient, settings: Settings, checkpointer: Any = None) -> Any:
    """Compile the investigation graph (``thread_id`` = investigation id)."""
    nodes = InvestigationNodes(tools, llm, settings)
    g = StateGraph(InvestigationState)
    for name in NODE_ORDER:
        fn: Node = getattr(nodes, name)
        timed = name not in {"human_approval", "final_decision"}
        g.add_node(name, _timed(name, fn) if timed else fn)
    g.add_edge(START, NODE_ORDER[0])
    for a, b in pairwise(NODE_ORDER[:9]):  # linear chain up to verify
        g.add_edge(a, b)
    g.add_conditional_edges("verify", nodes.route_after_verify, ["llm_reasoning", "recommendation"])
    g.add_edge("recommendation", "human_approval")
    g.add_edge("human_approval", "final_decision")
    g.add_edge("final_decision", END)
    return g.compile(checkpointer=checkpointer or InMemorySaver())


def _payload(state: InvestigationState) -> dict[str, Any]:
    """What the analyst sees at the approval pause."""
    return {
        "alert_id": state["alert"]["alert_id"],
        "investigation_id": state.get("investigation_id", ""),
        "status": state["status"],
        "assessment": state.get("assessment"),
        "verification": state["verification"],
        "report": state.get("report"),
        "guardrail_flags": Evidence.model_validate(state["evidence"]).injection_flags(),
        "attempts": state["attempts"],
    }


def new_investigation_id() -> str:
    """Opaque investigation id (also the LangGraph thread id)."""
    return "INV-" + uuid.uuid4().hex[:16]


class TriageService:
    """Starts investigations, pauses them for a human, and resumes them with a decision."""

    def __init__(
        self,
        tools: Tools,
        llm: LLMClient,
        settings: Settings,
        alerts: Sequence[Alert],
        checkpointer: Any = None,
        store: InvestigationStore | None = None,
        alert_lookup: Callable[[str], Alert | None] | None = None,
    ) -> None:
        self.llm = llm
        self.settings = settings
        self.alerts = {a.alert_id: a for a in alerts}
        self.store: InvestigationStore = store or InMemoryInvestigationStore()
        self._lookup = alert_lookup
        self.graph = build_graph(tools, llm, settings, checkpointer)

    @staticmethod
    def _config(thread_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": thread_id}}

    def get_alert(self, alert_id: str) -> Alert:
        """A known alert (KeyError if neither preloaded nor found by the lookup)."""
        if alert_id in self.alerts:
            return self.alerts[alert_id]
        found = self._lookup(alert_id) if self._lookup else None
        if found is None:
            raise KeyError(alert_id)
        return found

    def resolve(self, ref: str) -> str:
        """Thread id for an investigation id, or the latest investigation of an alert id."""
        if self.store.get(ref) is not None:
            return ref
        latest = self.store.latest_for_alert(ref)
        return latest.investigation_id if latest else ref

    def state(self, ref: str) -> dict[str, Any]:
        """Current graph state values for an investigation (or an alert's latest)."""
        return dict(self.graph.get_state(self._config(self.resolve(ref))).values)

    def is_paused(self, ref: str) -> bool:
        """True when the investigation waits at ``human_approval``."""
        snapshot = self.graph.get_state(self._config(self.resolve(ref)))
        return tuple(snapshot.next) == ("human_approval",)

    def alert_status(self, alert_id: str) -> str:
        """new | awaiting_approval | approved | rejected | escalated | pending_information."""
        latest = self.store.latest_for_alert(alert_id)
        if latest is None:
            return "new"
        if self.is_paused(latest.investigation_id):
            return "awaiting_approval"
        if latest.decisions:
            return APPROVAL_STATUS[latest.decisions[-1].action]
        return latest.status

    def pending_payload(self, ref: str) -> dict[str, Any]:
        """The interrupt payload shown to the analyst."""
        snapshot = self.graph.get_state(self._config(self.resolve(ref)))
        return dict(snapshot.interrupts[0].value) if snapshot.interrupts else {}

    def triage(
        self,
        alert_id: str,
        thread_id: str | None = None,
        actor: str = "system",
        create: bool = True,
    ) -> TriageResult:
        """Run the agent until the human-approval pause; record metrics; return the result.

        ``create=False`` when the investigation record was already created (queued by the API).
        """
        alert = self.get_alert(alert_id)
        thread = thread_id or new_investigation_id()
        if create:
            self.store.create(thread, alert_id, actor)
        metrics = RunMetrics(
            alert_id=alert_id, model=self.llm.model_name, prompt_version=PROMPT_VERSION
        )
        initial: InvestigationState = {
            "investigation_id": thread,
            "alert": alert.model_dump(mode="json"),
            "errors": [],
            "evidence": {},
            "chunks": [],
            "raw_output": "",
            "llm_error": None,
            "assessment": None,
            "verification": {},
            "attempts": 0,
            "status": "pending",
            "report": None,
            "decision": None,
            "metrics": metrics.model_dump(mode="json"),
        }
        start = time.perf_counter()
        self.graph.invoke(initial, self._config(thread))
        values = dict(self.graph.get_state(self._config(thread)).values)
        run = RunMetrics.model_validate(values["metrics"])
        run.total_latency_ms = round((time.perf_counter() - start) * 1000, 3)
        append_jsonl(self.settings.runs_dir / "metrics.jsonl", run)
        result = _result(values, run, thread)
        self.store.save_result(thread, result)
        return result

    start = triage

    def decide(
        self,
        alert_id: str,
        action: str,
        note: str = "",
        thread_id: str | None = None,
        analyst: str = "unknown",
    ) -> Decision:
        """Resume a paused investigation with a human action and return the saved decision."""
        thread = thread_id or self.resolve(alert_id)
        if not self.is_paused(thread):
            raise NotPausedError(f"{thread} is not awaiting approval; investigate it first")
        approval = ApprovalInput.model_validate(
            {"action": action, "note": note, "analyst": analyst}
        )
        self.graph.invoke(Command(resume=approval.model_dump()), self._config(thread))
        decision = Decision.model_validate(self.state(thread)["decision"])
        self.store.save_decision(thread, decision)
        return decision


def _result(values: dict[str, Any], run: RunMetrics, investigation_id: str) -> TriageResult:
    evidence = Evidence.model_validate(values["evidence"])
    assessment = values.get("assessment")
    report = values.get("report")
    return TriageResult(
        alert_id=values["alert"]["alert_id"],
        investigation_id=investigation_id,
        status="verified" if values["status"] == "verified" else "unverified",
        assessment=Assessment.model_validate(assessment) if assessment else None,
        raw_output=values["raw_output"],
        verification=VerifyResult.model_validate(values["verification"]),
        attempts=values["attempts"],
        guardrail_flags=evidence.injection_flags(),
        evidence_errors=evidence.errors,
        citations=[RetrievedChunk.model_validate(c).citation for c in values["chunks"]],
        metrics=run.model_dump(mode="json"),
        report=InvestigationReport.model_validate(report) if report else None,
    )
