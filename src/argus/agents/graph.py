"""LangGraph triage agent.

gather_evidence -> retrieve_guidance -> assess -> verify -> (assess retry <= N | human_approval)
-> finalize. Graph state holds plain JSON dicts so the checkpointer never deserialises
arbitrary classes. The LLM never finalises: ``finalize`` runs only after a human resumes
the ``human_approval`` interrupt.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any, Protocol, TypedDict, TypeVar

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from argus.agents.prompts import (
    PROMPT_VERSION,
    assessment_schema,
    build_assess_messages,
    shown_transactions,
)
from argus.application.tools import ToolError, Tools
from argus.config import Settings
from argus.domain.models import (
    Alert,
    ApprovalInput,
    Assessment,
    Counterparty,
    Decision,
    Evidence,
    Failure,
    RetrievedChunk,
    TransactionView,
    TriageResult,
    VerifyResult,
)
from argus.domain.ports import LLMClient
from argus.domain.verifier import parse_assessment, verify
from argus.monitoring.run_metrics import RunMetrics, add_latency, append_jsonl

RULE_QUERIES = {
    "structuring": "structuring multiple cash deposits below the currency transaction report "
    "threshold to evade reporting",
    "rapid_pass_through": "funds received and quickly wired out to other accounts, money mule "
    "pass-through red flags",
    "fan_in": "many incoming transfers or deposits from unrelated senders into one account, "
    "funnel account and money mule red flags",
}
T = TypeVar("T")


class TriageState(TypedDict, total=False):
    """Graph state (all values are JSON-compatible)."""

    alert: dict[str, Any]
    evidence: dict[str, Any]
    chunks: list[dict[str, Any]]
    raw_output: str
    llm_error: str | None
    assessment: dict[str, Any] | None
    verification: dict[str, Any]
    attempts: int
    status: str
    decision: dict[str, Any] | None
    metrics: dict[str, Any]


class NotPausedError(RuntimeError):
    """Raised when a decision is submitted for a run that is not awaiting approval."""


class Node(Protocol):
    """A graph node: takes the state, returns a partial update."""

    def __call__(self, state: TriageState) -> dict[str, Any]: ...


def _timed(name: str, fn: Node) -> Node:
    """Wrap a node so its wall time is added to ``metrics.node_latency_ms[name]``."""

    def wrapper(state: TriageState) -> dict[str, Any]:
        start = time.perf_counter()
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


def build_graph(tools: Tools, llm: LLMClient, settings: Settings, checkpointer: Any = None) -> Any:
    """Compile the triage graph with an in-memory checkpointer (``thread_id`` per run)."""

    def gather_evidence(state: TriageState) -> dict[str, Any]:
        alert = Alert.model_validate(state["alert"])
        errors: list[str] = []
        acc = alert.account_id
        summary = _safe(errors, "get_account_summary", lambda: tools.get_account_summary(acc), None)
        days, rows = settings.evidence_days, settings.max_tool_rows
        txns: list[TransactionView] = _safe(
            errors, "get_transactions", lambda: tools.get_transactions(acc, days, rows), []
        )
        cps: list[Counterparty] = _safe(
            errors, "get_counterparties", lambda: tools.get_counterparties(acc), []
        )
        missing = set(alert.txn_ids) - {t.txn_id for t in txns}
        if txns and missing:
            errors.append(f"get_transactions: {len(missing)} flagged transactions not returned")
        ev = Evidence(
            alert=alert, summary=summary, transactions=txns, counterparties=cps, errors=errors
        )
        return {"evidence": ev.model_dump(mode="json")}

    def retrieve_guidance(state: TriageState) -> dict[str, Any]:
        alert = Alert.model_validate(state["alert"])
        evidence = dict(state["evidence"])
        errors = list(evidence["errors"])
        best: dict[str, RetrievedChunk] = {}
        for rule in alert.rule_ids:
            query = RULE_QUERIES.get(rule, rule)
            res = _safe(
                errors, "search_regulations", partial(tools.search_regulations, query), None
            )
            if res is None or res.no_answer:
                continue
            for c in res.chunks:
                if c.chunk_id not in best or c.score > best[c.chunk_id].score:
                    best[c.chunk_id] = c
        chunks = sorted(best.values(), key=lambda c: -c.score)[: settings.retrieve_k]
        evidence["errors"] = errors
        return {"chunks": [c.model_dump() for c in chunks], "evidence": evidence}

    def assess(state: TriageState) -> dict[str, Any]:
        evidence = Evidence.model_validate(state["evidence"])
        chunks = [RetrievedChunk.model_validate(c) for c in state["chunks"]]
        attempts = state.get("attempts", 0)
        failures = None
        if attempts:
            failures = [Failure.model_validate(f) for f in state["verification"]["failures"]]
        messages = build_assess_messages(
            evidence, chunks, settings, state.get("raw_output") if attempts else None, failures
        )
        metrics = dict(state["metrics"])
        metrics["llm_calls"] = metrics.get("llm_calls", 0) + 1
        try:
            shown = [t.txn_id for t in shown_transactions(evidence, settings)]
            schema = assessment_schema([c.citation for c in chunks], evidence.alert.txn_ids + shown)
            res = llm.generate(messages, json_schema=schema)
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

    def verify_node(state: TriageState) -> dict[str, Any]:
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
        elif attempts > settings.max_retries:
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

    def human_approval(state: TriageState) -> dict[str, Any]:
        # No side effects before interrupt(): this node re-runs from the top on resume.
        value = interrupt(_payload(state))
        approval = ApprovalInput.model_validate(value)
        return {"decision": approval.model_dump()}

    def finalize(state: TriageState) -> dict[str, Any]:
        if not state.get("decision"):
            raise NotPausedError("cannot finalize without human approval")
        approval = ApprovalInput.model_validate(state["decision"])
        assessment = state.get("assessment") or {}
        decision = Decision(
            alert_id=state["alert"]["alert_id"],
            action=approval.action,
            note=approval.note,
            status="verified" if state["status"] == "verified" else "unverified",
            risk_level=assessment.get("risk_level"),
            recommendation=assessment.get("recommendation"),
            guardrail_flags=Evidence.model_validate(state["evidence"]).injection_flags(),
            prompt_version=PROMPT_VERSION,
            model=llm.model_name,
            decided_at=datetime.now(UTC),
        )
        append_jsonl(settings.runs_dir / "decisions.jsonl", decision)
        return {"decision": decision.model_dump(mode="json")}

    def route(state: TriageState) -> str:
        return "assess" if state["status"] == "retrying" else "human_approval"

    g = StateGraph(TriageState)
    g.add_node("gather_evidence", _timed("gather_evidence", gather_evidence))
    g.add_node("retrieve_guidance", _timed("retrieve_guidance", retrieve_guidance))
    g.add_node("assess", _timed("assess", assess))
    g.add_node("verify", _timed("verify", verify_node))
    g.add_node("human_approval", human_approval)
    g.add_node("finalize", finalize)
    g.add_edge(START, "gather_evidence")
    g.add_edge("gather_evidence", "retrieve_guidance")
    g.add_edge("retrieve_guidance", "assess")
    g.add_edge("assess", "verify")
    g.add_conditional_edges("verify", route, ["assess", "human_approval"])
    g.add_edge("human_approval", "finalize")
    g.add_edge("finalize", END)
    return g.compile(checkpointer=checkpointer or InMemorySaver())


def _payload(state: TriageState) -> dict[str, Any]:
    """What the analyst sees at the approval pause."""
    return {
        "alert_id": state["alert"]["alert_id"],
        "status": state["status"],
        "assessment": state.get("assessment"),
        "verification": state["verification"],
        "guardrail_flags": Evidence.model_validate(state["evidence"]).injection_flags(),
        "attempts": state["attempts"],
    }


class TriageService:
    """Runs the graph per alert and resumes it with a human decision."""

    def __init__(
        self,
        tools: Tools,
        llm: LLMClient,
        settings: Settings,
        alerts: list[Alert],
        checkpointer: Any = None,
    ) -> None:
        self.llm = llm
        self.settings = settings
        self.alerts = {a.alert_id: a for a in alerts}
        self.graph = build_graph(tools, llm, settings, checkpointer)

    @staticmethod
    def _config(thread_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": thread_id}}

    def state(self, thread_id: str) -> dict[str, Any]:
        """Current graph state values for a thread."""
        return dict(self.graph.get_state(self._config(thread_id)).values)

    def is_paused(self, thread_id: str) -> bool:
        """True when the thread waits at ``human_approval``."""
        return tuple(self.graph.get_state(self._config(thread_id)).next) == ("human_approval",)

    def alert_status(self, alert_id: str) -> str:
        """new | awaiting_approval | approved | rejected (default thread = alert_id)."""
        if self.is_paused(alert_id):
            return "awaiting_approval"
        decision = self.state(alert_id).get("decision")
        if decision:
            return {"approve": "approved", "reject": "rejected"}[decision["action"]]
        return "new"

    def pending_payload(self, thread_id: str) -> dict[str, Any]:
        """The interrupt payload shown to the analyst."""
        snapshot = self.graph.get_state(self._config(thread_id))
        return dict(snapshot.interrupts[0].value) if snapshot.interrupts else {}

    def triage(self, alert_id: str, thread_id: str | None = None) -> TriageResult:
        """Run the agent until the human-approval pause; record metrics; return the result."""
        alert = self.alerts[alert_id]  # KeyError -> unknown alert
        thread = thread_id or alert_id
        metrics = RunMetrics(
            alert_id=alert_id, model=self.llm.model_name, prompt_version=PROMPT_VERSION
        )
        initial: TriageState = {
            "alert": alert.model_dump(mode="json"),
            "evidence": {},
            "chunks": [],
            "raw_output": "",
            "llm_error": None,
            "assessment": None,
            "verification": {},
            "attempts": 0,
            "status": "pending",
            "decision": None,
            "metrics": metrics.model_dump(mode="json"),
        }
        start = time.perf_counter()
        self.graph.invoke(initial, self._config(thread))
        values = self.state(thread)
        run = RunMetrics.model_validate(values["metrics"])
        run.total_latency_ms = round((time.perf_counter() - start) * 1000, 3)
        append_jsonl(self.settings.runs_dir / "metrics.jsonl", run)
        return _result(values, run)

    def decide(
        self, alert_id: str, action: str, note: str = "", thread_id: str | None = None
    ) -> Decision:
        """Resume a paused run with the analyst's approve/reject and return the saved decision."""
        thread = thread_id or alert_id
        if not self.is_paused(thread):
            raise NotPausedError(f"{thread} is not awaiting approval; triage it first")
        approval = ApprovalInput.model_validate({"action": action, "note": note})
        self.graph.invoke(Command(resume=approval.model_dump()), self._config(thread))
        return Decision.model_validate(self.state(thread)["decision"])


def _result(values: dict[str, Any], run: RunMetrics) -> TriageResult:
    evidence = Evidence.model_validate(values["evidence"])
    assessment = values.get("assessment")
    return TriageResult(
        alert_id=values["alert"]["alert_id"],
        status="verified" if values["status"] == "verified" else "unverified",
        assessment=Assessment.model_validate(assessment) if assessment else None,
        raw_output=values["raw_output"],
        verification=VerifyResult.model_validate(values["verification"]),
        attempts=values["attempts"],
        guardrail_flags=evidence.injection_flags(),
        evidence_errors=evidence.errors,
        citations=[RetrievedChunk.model_validate(c).citation for c in values["chunks"]],
        metrics=run.model_dump(mode="json"),
    )
