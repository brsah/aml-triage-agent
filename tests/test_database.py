"""PostgreSQL integration tests (T44-T48). Marked `db`: they need ARGUS_TEST_DATABASE_URL
pointing at a disposable PostgreSQL 16 + pgvector database whose name ends in ``_test``."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from argus.application.tools import Tools
from argus.bootstrap import ingest_frames, run_rules
from argus.config import Settings
from argus.database.repositories import (
    AlertRepository,
    AuditRepository,
    SqlTransactionSource,
    load_account_view,
)
from argus.database.session import unit_of_work
from argus.database.vector_store import PgVectorStore
from argus.domain.errors import ToolError
from argus.domain.models import Chunk
from argus.domain.rules import generate_alerts
from argus.infrastructure.memory_store import InMemoryTransactionSource
from argus.infrastructure.synthetic import generate
from argus.rag.embedders import HashingEmbedder

pytestmark = pytest.mark.db


def _sorted(df: pd.DataFrame) -> pd.DataFrame:
    return df.sort_values(["txn_id", "direction"]).reset_index(drop=True)


def test_t44_ingest_is_idempotent_and_view_round_trips(db_factory: Any) -> None:
    """T44: ingesting generated data twice inserts once; the stored account view equals the
    generator's view."""
    data = generate(n_accounts=40, days=20, seed=3)
    n_acc, n_tx = ingest_frames(db_factory, data.transactions, data.accounts)
    assert n_acc == 40 and n_tx == len(data.transactions)
    assert ingest_frames(db_factory, data.transactions, data.accounts) == (0, 0)
    with db_factory() as s:
        view = load_account_view(s)
    pd.testing.assert_frame_equal(
        _sorted(view), _sorted(data.transactions), check_dtype=False, check_exact=False
    )


def test_t45_sql_source_matches_in_memory_tools(db_factory: Any, settings: Settings) -> None:
    """T45: tools over PostgreSQL return the same summary/transactions/counterparties as the
    in-memory source; unknown accounts raise not_found."""
    data = generate(n_accounts=30, days=20, seed=5)
    ingest_frames(db_factory, data.transactions, data.accounts)
    sql = Tools(SqlTransactionSource(db_factory), None, settings)
    mem = Tools(InMemoryTransactionSource(data.transactions, data.accounts), None, settings)
    acc = "ACC00003"
    assert sql.get_account_summary(acc) == mem.get_account_summary(acc)
    assert sql.get_transactions(acc, 30, 50) == mem.get_transactions(acc, 30, 50)
    assert sql.get_counterparties(acc) == mem.get_counterparties(acc)
    with pytest.raises(ToolError) as err:
        sql.get_account_summary("NOPE")
    assert err.value.code == "not_found"


def test_t46_rules_persist_alerts_once_with_audit(db_factory: Any, settings: Settings) -> None:
    """T46: run_rules stores exactly the alerts the rules produce, re-runs add none, and each
    creation is audited."""
    data = generate(n_accounts=120, days=40, seed=11)
    ingest_frames(db_factory, data.transactions, data.accounts)
    expected = generate_alerts(data.transactions, settings)
    new = run_rules(settings, db_factory)
    assert sorted(new) == sorted(a.alert_id for a in expected) and new
    assert run_rules(settings, db_factory) == []
    with db_factory() as s:
        stored = AlertRepository(s).list()
        events = AuditRepository(s).recent(limit=1000, activities=["alert_creation"])
    assert [a for a, _ in stored] == expected
    assert {st for _, st in stored} == {"open"}
    assert sorted(e["details"]["alert_id"] for e in events) == sorted(new)


def test_t47_pgvector_retrieval_and_filter(db_factory: Any) -> None:
    """T47: pgvector cosine search finds the source chunk, filters by doc_type, upserts."""
    store = PgVectorStore(db_factory, HashingEmbedder(dim=1024))
    chunks = [
        Chunk(chunk_id="c1", doc="ctr", page=1, text="cash deposits below the 10,000 threshold"),
        Chunk(chunk_id="c2", doc="mule", page=2, text="many senders then rapid outgoing wires"),
        Chunk(chunk_id="c3", doc="policy", page=1, text="ten distinct senders", doc_type="policy"),
    ]
    assert store.add(chunks) == 3 and store.add(chunks[:1]) == 1 and store.count() == 3
    res = store.retrieve("rapid outgoing wires from many senders", k=2, threshold=0.1)
    assert res.chunks[0].chunk_id == "c2" and not res.no_answer
    pol = store.retrieve("senders", k=5, threshold=0.0, doc_type="policy")
    assert [c.chunk_id for c in pol.chunks] == ["c3"]
    with pytest.raises(ValueError):
        PgVectorStore(db_factory, HashingEmbedder(dim=64))


def test_t48_audit_log_is_append_only(db_factory: Any) -> None:
    """T48: audit rows can be inserted but never updated, deleted, or truncated."""
    with unit_of_work(db_factory) as s:
        event_id = AuditRepository(s).append("alice", "login", {"ip": "10.0.0.1"})
    for stmt in (
        f"UPDATE audit_logs SET actor = 'mallory' WHERE event_id = {event_id}",
        "DELETE FROM audit_logs",
        "TRUNCATE audit_logs",
    ):
        with pytest.raises(DBAPIError, match="append-only"), unit_of_work(db_factory) as s:
            s.execute(text(stmt))
    with db_factory() as s:
        assert AuditRepository(s).recent()[0]["actor"] == "alice"


def _seed_alert(db_factory: Any, settings: Settings) -> str:
    data = generate(n_accounts=120, days=40, seed=11)
    ingest_frames(db_factory, data.transactions, data.accounts)
    return run_rules(settings, db_factory)[0]


def _db_service(db_factory: Any, settings: Settings, checkpointer: Any = None) -> Any:
    from argus.agents.graph import TriageService
    from argus.bootstrap import alert_lookup
    from argus.database.investigation_store import SqlInvestigationStore
    from argus.infrastructure.llm import FakeLLM

    tools = Tools(SqlTransactionSource(db_factory), None, settings)
    reply = {
        "risk_level": "low",
        "summary": "Activity may warrant monitoring.",
        "reasons": [],
        "recommendation": "monitor",
        "confidence": 0.4,
    }
    return TriageService(
        tools,
        FakeLLM([reply]),
        settings,
        [],
        checkpointer,
        store=SqlInvestigationStore(db_factory),
        alert_lookup=alert_lookup(db_factory),
    )


def test_t59_investigation_and_approval_are_persisted(db_factory: Any, settings: Settings) -> None:
    """T59: an investigation, its result, the approval, alert statuses, and audit events are
    stored in PostgreSQL."""
    alert_id = _seed_alert(db_factory, settings)
    svc = _db_service(db_factory, settings)
    result = svc.triage(alert_id, actor="analyst-1")
    with db_factory() as s:
        assert AlertRepository(s).get(alert_id)[1] == "awaiting_approval"  # type: ignore[index]
    decision = svc.decide(alert_id, "escalate", note="send to FIU", analyst="manager-1")
    record = svc.store.get(result.investigation_id)
    assert (
        record.status == "escalated" and record.result.investigation_id == result.investigation_id
    )
    assert [d.action for d in record.decisions] == ["escalate"]
    assert record.decisions[0].analyst == "manager-1" == decision.analyst
    with db_factory() as s:
        assert AlertRepository(s).get(alert_id)[1] == "escalated"  # type: ignore[index]
        activities = [e["activity"] for e in AuditRepository(s).recent(limit=10)]
    assert activities[:3] == ["approval", "investigation", "investigation"]


def test_t60_postgres_checkpointer_resumes_in_another_process(
    db_factory: Any, settings: Settings, db_url: str
) -> None:
    """T60: an investigation started by one service instance is approved through a second
    instance sharing only PostgreSQL (as API and worker replicas do)."""
    from pydantic import SecretStr

    from argus.bootstrap import postgres_checkpointer

    s = settings.model_copy(update={"database_url": SecretStr(db_url)})
    alert_id = _seed_alert(db_factory, s)
    saver_a, close_a = postgres_checkpointer(s)
    saver_b, close_b = postgres_checkpointer(s, setup=False)
    try:
        started = _db_service(db_factory, s, saver_a).triage(alert_id)
        other = _db_service(db_factory, s, saver_b)
        assert other.is_paused(alert_id)
        decision = other.decide(alert_id, "approve", analyst="manager-2")
        assert decision.investigation_id == started.investigation_id
        assert other.alert_status(alert_id) == "approved"
    finally:
        close_a()
        close_b()


def test_t73_sql_platform_stores(db_factory: Any, settings: Settings) -> None:
    """T73: users, config overrides, alert listing filters, and the audit sink work against
    PostgreSQL exactly like their in-memory counterparts."""
    from argus.application.usecases import generate_alerts_usecase
    from argus.database.platform_stores import (
        SqlAlertStore,
        SqlAuditSink,
        SqlConfigStore,
        SqlLedgerStore,
        SqlUserStore,
    )

    users = SqlUserStore(db_factory)
    created = users.create("alice", "manager", "argon2-hash")
    assert created.role == "manager" and users.get("alice").password_hash == "argon2-hash"  # type: ignore[union-attr]
    with pytest.raises(ValueError):
        users.create("alice", "admin", "x")
    with pytest.raises(DBAPIError):  # CHECK constraint on role
        users.create("bob", "superuser", "x")

    config = SqlConfigStore(db_factory)
    config.set("fanin_min_senders", 12, "admin")
    config.set("fanin_min_senders", 14, "admin")
    assert config.get_all() == {"fanin_min_senders": 14}

    data = generate(n_accounts=120, days=40, seed=11)
    ledger = SqlLedgerStore(db_factory)
    ledger.ingest_customers(data.accounts)
    from argus.domain.ledger import to_ledger

    ledger.ingest_transactions(to_ledger(data.transactions))
    alerts, audit = SqlAlertStore(db_factory), SqlAuditSink(db_factory)
    new = generate_alerts_usecase(ledger, alerts, audit, settings, "analyst")
    listed = alerts.list(limit=1000)
    assert sorted(r.alert.alert_id for r in listed) == sorted(new)
    high = alerts.list(severity="high", limit=1000)
    assert all(r.alert.severity == "high" for r in high)
    assert alerts.list(status="closed") == [] and alerts.get("nope") is None
    events = audit.recent(limit=5, activity="alert_creation", actor="analyst")
    assert events and events[0].details["alert_id"] in new


def test_t77_risk_scores_are_stored_on_customers(db_factory: Any, settings: Settings) -> None:
    """T77: scoring writes 0-100 scores to customers.risk_score (CHECK-constrained) and the
    SQL source returns them in the KYC profile the agent reads."""
    from argus.database.platform_stores import SqlLedgerStore

    data = generate(n_accounts=20, days=20, seed=4)
    ingest_frames(db_factory, data.transactions, data.accounts)
    ledger = SqlLedgerStore(db_factory)
    accounts = ledger.accounts()
    assert len(accounts) == 20 and set(accounts.columns) == {
        "account_id",
        "customer_id",
        "opened_at",
    }
    assert ledger.set_risk_scores({"C00001": 87.456, "C00002": 3.0}) == 2
    profile = ledger.customer_profile("ACC00001")
    assert profile is not None and profile.risk_score == 87.46
    with pytest.raises(DBAPIError):
        ledger.set_risk_scores({"C00003": 150.0})


def test_t84_production_platform_end_to_end(
    db_factory: Any, settings: Settings, db_url: str
) -> None:
    """T84: the production assembly (load_platform: SQL stores, pgvector, Postgres
    checkpointer, background dispatcher, trained model) serves the full flow over HTTP."""
    import time

    from fastapi.testclient import TestClient
    from pydantic import SecretStr

    from argus.api.app import create_app
    from argus.auth.security import hash_password
    from argus.bootstrap import load_platform
    from argus.infrastructure.llm import FakeLLM

    s = settings.model_copy(update={"database_url": SecretStr(db_url)})
    data = generate(n_accounts=120, days=40, seed=11)
    ingest_frames(db_factory, data.transactions, data.accounts)
    reply = {
        "risk_level": "low",
        "summary": "Activity may warrant monitoring.",
        "reasons": [],
        "recommendation": "monitor",
        "confidence": 0.4,
    }
    platform = load_platform(
        s, llm=FakeLLM([reply]), embedder=HashingEmbedder(dim=1024), dispatch="inline"
    )
    try:
        assert platform.ready() and platform.scorer is not None
        platform.users.create("ana", "analyst", hash_password("correct-horse-battery"))
        platform.users.create("max", "manager", hash_password("correct-horse-battery"))
        client = TestClient(create_app(platform))

        def login(user: str) -> dict[str, str]:
            tok = client.post(
                "/auth/token", data={"username": user, "password": "correct-horse-battery"}
            )
            return {"Authorization": f"Bearer {tok.json()['access_token']}"}

        ana, mgr = login("ana"), login("max")
        assert client.post("/risk/score", headers=ana).json()["customers_scored"] == 120
        alert_id = client.post("/alerts/generate", headers=ana).json()["created"][0]
        inv = client.post("/investigations/start", headers=ana, json={"alert_id": alert_id}).json()
        for _ in range(120):
            rec = client.get(f"/investigations/{inv['investigation_id']}", headers=ana).json()
            if rec["status"] != "running":
                break
            time.sleep(0.25)
        assert rec["status"] == "awaiting_approval", rec["status"]
        body = {"investigation_id": inv["investigation_id"], "decision": "approve"}
        assert client.post("/approvals", headers=mgr, json=body).status_code == 200
        assert client.get(f"/alerts/{alert_id}", headers=ana).json()["status"] == "approved"
        assert client.get("/analytics/dashboard", headers=ana).json()["closed_alerts"] == 1
    finally:
        platform.close()
