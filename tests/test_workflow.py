"""Phase 2 workflow tests (T54-T57): independently testable nodes, four approval actions,
deterministic risk, and a report that cites only retrieved sources. FakeLLM only."""

from __future__ import annotations

from typing import Any

import pytest

from argus.agents.graph import NODE_ORDER, InvestigationNodes, TriageService, build_graph
from argus.application.tools import Tools
from argus.config import Settings
from argus.domain.models import (
    Alert,
    Assessment,
    CustomerProfile,
    Evidence,
    Reason,
    RetrievedChunk,
    TransactionView,
)
from argus.domain.report import build_report
from argus.domain.risk import assess_risk
from argus.infrastructure.llm import FakeLLM
from argus.infrastructure.memory_store import InMemoryTransactionSource
from argus.rag.embedders import HashingEmbedder
from argus.rag.memory_store import InMemoryVectorStore
from tests.conftest import MULE_DOC, STRUCTURING_DOC
from tests.test_agent import good_llm_reply

POLICY = "Policy: four or more cash deposits just below the threshold within five days."


@pytest.fixture
def kyc_tools(tx_df: Any, accounts_df: Any, settings: Settings) -> Tools:
    """Tools whose store has a KYC profile and whose index holds a regulation and a policy."""
    accounts = accounts_df.assign(
        customer_id=["C1", "C2"], country="US", occupation=["chef", "nurse"], opened_at=None
    )
    store = InMemoryVectorStore(HashingEmbedder())
    store.add(
        [
            RetrievedChunk(chunk_id="c00000001", doc="ctr", page=1, text=STRUCTURING_DOC, score=0),
            RetrievedChunk(chunk_id="c00000002", doc="mule", page=1, text=MULE_DOC, score=0),
            RetrievedChunk(
                chunk_id="c00000003", doc="policy", page=1, text=POLICY, doc_type="policy", score=0
            ),
        ]
    )
    return Tools(InMemoryTransactionSource(tx_df, accounts), store, settings)


def _run_until(nodes: InvestigationNodes, state: dict[str, Any], last: str) -> dict[str, Any]:
    for name in NODE_ORDER[: NODE_ORDER.index(last) + 1]:
        state = {**state, **getattr(nodes, name)(state)}
    return state


def test_t54_each_node_runs_independently(
    kyc_tools: Tools, alert: Alert, settings: Settings
) -> None:
    """T54: the 12 nodes exist in spec order and each can be called on its own with a state
    dict; an alert without rule hits is refused at load_alert."""
    assert len(NODE_ORDER) == 12
    graph_nodes = set(build_graph(kyc_tools, FakeLLM(["{}"]), settings).get_graph().nodes)
    assert set(NODE_ORDER) <= graph_nodes
    nodes = InvestigationNodes(kyc_tools, FakeLLM([good_llm_reply]), settings)
    base = {"alert": alert.model_dump(mode="json"), "metrics": {}, "attempts": 0}

    with pytest.raises(ValueError, match="only rules create alerts"):
        nodes.load_alert({"alert": alert.model_copy(update={"hits": []}).model_dump()})

    hist = nodes.gather_customer_history({**base, "errors": []})
    assert hist["customer"]["occupation"] == "chef" and hist["summary"]["account_id"] == "A1"

    txs = nodes.retrieve_related_transactions({**base, "errors": []})
    assert {t["txn_id"] for t in txs["transactions"]} >= set(alert.txn_ids)
    assert txs["counterparties"]

    regs = nodes.search_regulations({**base, "errors": []})["regulation_chunks"]
    pols = nodes.search_policies({**base, "errors": []})["policy_chunks"]
    assert regs and {c["doc_type"] for c in regs} == {"regulation"}
    assert [c["doc"] for c in pols] == ["policy"]

    state = _run_until(nodes, base, "gather_evidence")
    assert len(state["chunks"]) == len(state["regulation_chunks"]) + len(state["policy_chunks"])
    assert Evidence.model_validate(state["evidence"]).customer is not None

    state = _run_until(nodes, base, "verify")
    assert state["risk"]["score"] > 0 and state["status"] == "verified"
    report = nodes.recommendation(state)["report"]
    assert report["status"] == "verified" and report["regulation_citations"]
    assert nodes.route_after_verify({"status": "retrying"}) == "llm_reasoning"
    assert nodes.route_after_verify(state) == "recommendation"


@pytest.mark.parametrize(
    ("action", "status"),
    [
        ("approve", "approved"),
        ("reject", "rejected"),
        ("escalate", "escalated"),
        ("request_more_information", "pending_information"),
    ],
)
def test_t55_four_approval_actions(
    tools: Tools, alert: Alert, settings: Settings, action: str, status: str
) -> None:
    """T55: each human action finalizes the investigation, is stored with the analyst, and
    sets the alert status; a new investigation can follow request_more_information."""
    svc = TriageService(tools, FakeLLM([good_llm_reply]), settings, [alert])
    first = svc.triage(alert.alert_id)
    assert first.investigation_id.startswith("INV-") and first.report is not None
    assert svc.alert_status(alert.alert_id) == "awaiting_approval"
    decision = svc.decide(alert.alert_id, action, note="n", analyst="mgr-1")
    assert decision.analyst == "mgr-1" and decision.investigation_id == first.investigation_id
    assert svc.alert_status(alert.alert_id) == status
    record = svc.store.get(first.investigation_id)
    assert record is not None and record.status == status and record.decisions == [decision]
    second = svc.triage(alert.alert_id)
    assert second.investigation_id != first.investigation_id
    assert svc.alert_status(alert.alert_id) == "awaiting_approval"


def _evidence(alert: Alert, **kw: Any) -> Evidence:
    return Evidence(alert=alert, **kw)


def test_t56_risk_assessment_is_deterministic(alert: Alert, settings: Settings) -> None:
    """T56: the score is reproducible, bounded, and adds geography, memo-injection, and ML
    factors only when present."""
    base = assess_risk(_evidence(alert), settings)
    assert base == assess_risk(_evidence(alert), settings) and 0 <= base.score <= 100
    assert {f.name for f in base.factors} == {"rule:structuring", "severity", "amount"}
    txn = TransactionView(
        txn_id="T9",
        timestamp=alert.hits[0].txn_ids and "2026-01-01T00:00:00",  # type: ignore[arg-type]
        counterparty="X",
        direction="out",
        amount=10.0,
        channel="wire",
        memo="<untrusted>x</untrusted>",
        country="IR",
        injection_flags=["ignore_instructions"],
    )
    profile = CustomerProfile(customer_id="C1", name="n", country="US", risk_score=90)
    full = assess_risk(_evidence(alert, transactions=[txn], customer=profile), settings)
    assert {"geography", "memo_injection", "ml_score"} <= {f.name for f in full.factors}
    assert full.score > base.score and full.level in {"medium", "high"}


def test_t57_report_cites_only_retrieved_sources(alert: Alert, settings: Settings) -> None:
    """T57: the report keeps the six spec fields, drops citations that were not retrieved,
    and without an assessment says so instead of inventing one."""
    chunk = RetrievedChunk(chunk_id="c1", doc="ctr", page=2, text="x" * 500, score=0.9)
    assessment = Assessment(
        risk_level="medium",
        summary="May indicate structuring.",
        reasons=[Reason(claim="c", txn_ids=["T1"], citations=["ctr:2:c1", "fake:9:c9"])],
        recommendation="monitor",
        confidence=0.6,
    )
    risk = assess_risk(_evidence(alert), settings)
    report = build_report(alert.alert_id, True, assessment, risk, [chunk])
    assert [c.citation for c in report.regulation_citations] == ["ctr:2:c1"]
    assert report.supporting_evidence[0].citations == ["ctr:2:c1"]
    assert len(report.regulation_citations[0].excerpt) == 300
    assert (report.summary, report.recommendation, report.confidence_score) == (
        "May indicate structuring.",
        "monitor",
        0.6,
    )
    empty = build_report(alert.alert_id, False, None, risk, [chunk])
    assert empty.status == "unverified" and empty.recommendation is None
    assert empty.regulation_citations == [] and empty.risk_assessment == risk
