"""API tests over the in-memory platform (T35-T36, T61-T68). FakeLLM only, no network."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from argus.api.app import create_app
from argus.api.platform import Platform, in_memory_platform
from argus.auth.security import create_access_token, hash_password
from argus.config import Settings
from argus.domain.ledger import to_ledger
from argus.infrastructure.llm import FakeLLM
from argus.rag.memory_store import InMemoryVectorStore
from tests.test_agent import good_llm_reply

PASSWORD = "correct-horse-battery"
ROLES = ("admin", "analyst", "manager", "auditor")


def responder(messages: list[dict[str, str]]) -> str:
    """Q&A answers for /ask, otherwise a well-behaved assessment."""
    if "Answer the question" in messages[-1]["content"]:
        cite = messages[-1]["content"].split("Allowed citation ids: ")[1].split(",")[0].strip()
        return json.dumps({"answer": "Structuring evades the CTR.", "citations": [cite, "x:1:c9"]})
    return good_llm_reply(messages)


@pytest.fixture
def platform(
    tx_df: pd.DataFrame,
    accounts_df: pd.DataFrame,
    reg_index: InMemoryVectorStore,
    settings: Settings,
) -> Platform:
    """In-memory platform with the fixture ledger, KYC data, index, and one user per role."""
    accounts = accounts_df.assign(
        customer_id=["C1", "C2"],
        country="US",
        occupation=["chef", "nurse"],
        opened_at=pd.Timestamp("2020-01-01"),
    )
    p = in_memory_platform(settings, FakeLLM([responder]), reg_index, to_ledger(tx_df), accounts)
    for role in ROLES:
        p.users.create(role, role, hash_password(PASSWORD))
    p.users.create("analyst2", "analyst", hash_password(PASSWORD))
    return p


@pytest.fixture
def client(platform: Platform) -> TestClient:
    """Test client over the in-memory platform."""
    return TestClient(create_app(platform))


def login(client: TestClient, username: str, password: str = PASSWORD) -> dict[str, str]:
    """Bearer header for ``username``."""
    resp = client.post("/auth/token", data={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _start(client: TestClient, headers: dict[str, str]) -> dict[str, Any]:
    alert_id = client.post("/alerts/generate", headers=headers).json()["created"][0]
    resp = client.post("/investigations/start", headers=headers, json={"alert_id": alert_id})
    assert resp.status_code == 202, resp.text
    return {"alert_id": alert_id, **resp.json()}


def test_t35_health_auth_and_not_found(client: TestClient) -> None:
    """T35: health is public; protected routes need a valid bearer token (401); unknown
    alert is 404; a malformed body is 422."""
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/health/ready").status_code == 200
    assert client.get("/alerts").status_code == 401
    assert client.get("/alerts", headers={"Authorization": "Bearer nope"}).status_code == 401
    h = login(client, "analyst")
    assert client.get("/alerts/AL-missing", headers=h).status_code == 404
    assert client.post("/investigations/start", headers=h, json={}).status_code == 422
    assert client.get("/auth/me", headers=h).json()["role"] == "analyst"


def test_t36_full_flow_generate_investigate_approve(client: TestClient, platform: Platform) -> None:
    """T36: rules create the alert, the agent investigates to the approval pause, a manager
    approves, statuses update, and a second decision is refused (409)."""
    analyst, manager = login(client, "analyst"), login(client, "manager")
    started = _start(client, analyst)
    assert started["status"] == "awaiting_approval"
    inv = client.get(f"/investigations/{started['investigation_id']}", headers=analyst).json()
    report = inv["result"]["report"]
    assert inv["status"] == "awaiting_approval" and report["status"] == "verified"
    assert set(report) >= {
        "summary",
        "risk_assessment",
        "supporting_evidence",
        "regulation_citations",
        "confidence_score",
        "recommendation",
    }
    alert = client.get(f"/alerts/{started['alert_id']}", headers=analyst).json()
    assert alert["status"] == "awaiting_approval"
    assert alert["latest_investigation"]["investigation_id"] == started["investigation_id"]
    body = {"investigation_id": started["investigation_id"], "decision": "approve", "note": "ok"}
    dec = client.post("/approvals", headers=manager, json=body)
    assert dec.status_code == 200 and dec.json()["analyst"] == "manager"
    assert (
        client.get(f"/alerts/{started['alert_id']}", headers=analyst).json()["status"] == "approved"
    )
    assert client.post("/approvals", headers=manager, json=body).status_code == 409
    again = client.post(
        "/investigations/start", headers=analyst, json={"alert_id": started["alert_id"]}
    )
    assert again.status_code == 409


def test_t61_rbac_matrix(client: TestClient) -> None:
    """T61: analyst investigates but cannot approve or ingest; manager approves but cannot
    investigate; auditor reads alerts and audit but writes nothing; admin can do all."""
    h = {r: login(client, r) for r in ROLES}
    tx = {
        "transactions": [
            {
                "transaction_id": "X1",
                "sender_account": "EXT",
                "receiver_account": "A2",
                "amount": "10.00",
                "timestamp": "2026-01-05T10:00:00",
            }
        ]
    }
    assert client.post("/transactions", headers=h["analyst"], json=tx).status_code == 403
    assert client.post("/transactions", headers=h["admin"], json=tx).status_code == 200
    assert client.post("/alerts/generate", headers=h["manager"]).status_code == 403
    assert client.post("/alerts/generate", headers=h["auditor"]).status_code == 403
    started = _start(client, h["analyst"])
    approval = {"investigation_id": started["investigation_id"], "decision": "reject"}
    assert client.post("/approvals", headers=h["analyst"], json=approval).status_code == 403
    assert client.post("/approvals", headers=h["auditor"], json=approval).status_code == 403
    for role in ROLES:
        assert client.get("/alerts", headers=h[role]).status_code == 200
    assert client.get("/audit", headers=h["auditor"]).status_code == 200
    assert client.get("/audit", headers=h["analyst"]).status_code == 403
    assert client.get("/users", headers=h["admin"]).status_code == 200
    assert client.get("/users", headers=h["manager"]).status_code == 403
    assert client.post("/approvals", headers=h["admin"], json=approval).status_code == 200


def test_t62_four_eyes_rule(client: TestClient) -> None:
    """T62: whoever started an investigation cannot decide it, even as admin."""
    admin = login(client, "admin")
    started = _start(client, admin)
    body = {"investigation_id": started["investigation_id"], "decision": "approve"}
    resp = client.post("/approvals", headers=admin, json=body)
    assert resp.status_code == 403 and "four-eyes" in resp.json()["detail"]


def test_t63_login_hardening(client: TestClient, platform: Platform, settings: Settings) -> None:
    """T63: bad passwords fail (and are audited), repeated attempts are rate limited, and
    tampered, expired, deactivated, or role-changed tokens are rejected."""
    bad = client.post("/auth/token", data={"username": "manager", "password": "wrong-password"})
    assert bad.status_code == 401
    assert platform.audit.recent(activity="login")[0].details["outcome"] == "failure"
    for _ in range(settings.login_rate_limit_per_minute):
        client.post("/auth/token", data={"username": "ghost", "password": "x" * 12})
    limited = client.post("/auth/token", data={"username": "ghost", "password": "x" * 12})
    assert limited.status_code == 429 and "Retry-After" in limited.headers

    token = login(client, "auditor")["Authorization"]
    tampered = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
    assert client.get("/alerts", headers={"Authorization": tampered}).status_code == 401
    expired_settings = settings.model_copy(update={"access_token_minutes": -1})
    from argus.auth.rbac import Role

    expired, _ = create_access_token("auditor", Role.AUDITOR, expired_settings)
    headers = {"Authorization": f"Bearer {expired}"}
    assert client.get("/alerts", headers=headers).status_code == 401
    forged, _ = create_access_token("auditor", Role.ADMIN, settings)  # role not on file
    assert client.get("/users", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


def test_t64_audit_trail_covers_spec_events(client: TestClient, platform: Platform) -> None:
    """T64: login, alert creation, investigation, approval, and configuration change are all
    recorded, with actors; the in-memory sink exposes no update or delete."""
    analyst, manager, admin = (
        login(client, "analyst"),
        login(client, "manager"),
        login(client, "admin"),
    )
    started = _start(client, analyst)
    client.post(
        "/approvals",
        headers=manager,
        json={"investigation_id": started["investigation_id"], "decision": "escalate"},
    )
    client.put("/config", headers=admin, json={"key": "fanin_min_senders", "value": 12})
    events = client.get("/audit", headers=admin, params={"limit": 1000}).json()
    activities = {e["activity"] for e in events}
    assert {
        "login",
        "alert_creation",
        "investigation",
        "approval",
        "configuration_change",
    } <= activities
    approval = next(e for e in events if e["activity"] == "approval")
    assert approval["actor"] == "manager" and approval["details"]["decision"] == "escalate"
    assert not any(hasattr(platform.audit, m) for m in ("update", "delete", "clear"))


def test_t90_demo_account_cannot_see_visitors_details(
    client: TestClient, platform: Platform, settings: Settings
) -> None:
    """T90: the public demo account gets the audit trail without IP addresses or login names,
    also through the actor filter; a real auditor and the stored events keep everything."""
    platform.settings = settings.model_copy(update={"demo_username": "demo"})
    platform.users.create("demo", "auditor", hash_password(PASSWORD))
    client.post("/auth/token", data={"username": "visitor@example.com", "password": "x" * 12})
    demo, auditor = login(client, "demo"), login(client, "auditor")

    raw = client.get("/audit", headers=demo, params={"limit": 1000})
    assert "visitor@example.com" not in raw.text and '"ip"' not in raw.text
    logins = [e for e in raw.json() if e["activity"] == "login"]
    assert [e["actor"] for e in logins] == ["hidden", "demo", "hidden"]
    assert logins[-1]["details"] == {"outcome": "failure"}
    guess = client.get("/audit", headers=demo, params={"actor": "visitor@example.com"})
    assert guess.json() == []
    assert len(client.get("/audit", headers=demo, params={"actor": "demo"}).json()) == 1

    full = client.get("/audit", headers=auditor, params={"actor": "visitor@example.com"}).json()
    assert len(full) == 1 and full[0]["details"]["ip"]
    assert all("ip" in e.details for e in platform.audit.recent(activity="login"))


def test_t65_input_validation_and_security_headers(client: TestClient, settings: Settings) -> None:
    """T65: negative amounts, unknown fields, injection-shaped ids, oversized batches and
    bodies are refused; responses carry security headers and a request id."""
    admin = login(client, "admin")
    good = {
        "transaction_id": "T1",
        "sender_account": "A",
        "receiver_account": "B",
        "amount": "5.00",
        "timestamp": "2026-01-01T00:00:00",
    }
    for bad in (
        {**good, "amount": "-5"},
        {**good, "extra": 1},
        {**good, "transaction_id": "1; DROP TABLE transactions;--"},
        {**good, "currency": "usd"},
    ):
        resp = client.post("/transactions", headers=admin, json={"transactions": [bad]})
        assert resp.status_code == 422, bad
    batch = {"transactions": [good] * (settings.max_ingest_batch + 1)}
    assert client.post("/transactions", headers=admin, json=batch).status_code == 413
    huge = {"Content-Length": str(settings.max_request_bytes + 1), **admin}
    assert client.post("/transactions", headers=huge, content=b"{}").status_code == 413
    resp = client.get("/health", headers={"X-Request-ID": "abc-123"})
    assert resp.headers["X-Request-ID"] == "abc-123"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'none'" in resp.headers["Content-Security-Policy"]


def test_t66_config_overrides_change_rules(client: TestClient) -> None:
    """T66: an admin override changes what the rules flag; bad keys/values are 422; only
    admins may write."""
    admin, analyst = login(client, "admin"), login(client, "analyst")
    put = client.put("/config", headers=admin, json={"key": "structuring_min_count", "value": 6})
    assert put.status_code == 200 and put.json()["value"] == 6
    assert client.post("/alerts/generate", headers=analyst).json()["created"] == []
    cfg = client.get("/config", headers=analyst).json()
    assert cfg["effective"]["structuring_min_count"] == 6
    assert (
        client.put("/config", headers=admin, json={"key": "jwt_secret", "value": "x"}).status_code
        == 422
    )
    assert (
        client.put(
            "/config", headers=admin, json={"key": "fanin_min_senders", "value": "lots"}
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/config", headers=analyst, json={"key": "fanin_min_senders", "value": 3}
        ).status_code
        == 403
    )
    client.put("/config", headers=admin, json={"key": "structuring_min_count", "value": 4})
    assert len(client.post("/alerts/generate", headers=analyst).json()["created"]) == 1


def test_t67_analytics(client: TestClient) -> None:
    """T67: dashboard and trend numbers match a hand-counted scenario."""
    analyst, manager = login(client, "analyst"), login(client, "manager")
    started = _start(client, analyst)
    client.post(
        "/approvals",
        headers=manager,
        json={"investigation_id": started["investigation_id"], "decision": "approve"},
    )
    dash = client.get("/analytics/dashboard", headers=analyst).json()
    assert (dash["total_alerts"], dash["open_alerts"], dash["closed_alerts"]) == (1, 0, 1)
    assert dash["top_rules"] == [["structuring", 1]]
    assert dash["false_positive_rate"] == 1.0 and dash["model_agreement_rate"] == 1.0
    assert dash["verified_rate"] == 1.0 and dash["avg_investigation_seconds"] >= 0
    trend = client.get("/analytics/trends", headers=analyst, params={"days": 7}).json()
    assert len(trend["days"]) == 7 and trend["days"][-1]["alerts"] == 1
    assert trend["decisions_by_analyst"] == {"manager": 1}


def test_t68_prometheus_metrics(client: TestClient, platform: Platform) -> None:
    """T68: /metrics exposes the spec's metric families; a configured token is enforced."""
    analyst, manager = login(client, "analyst"), login(client, "manager")
    started = _start(client, analyst)
    client.post(
        "/approvals",
        headers=manager,
        json={"investigation_id": started["investigation_id"], "decision": "reject"},
    )
    text = client.get("/metrics").text
    for name in (
        "alert_generation_latency_seconds",
        "investigation_latency_seconds",
        "llm_latency_seconds",
        "token_usage_total",
        "approval_time_seconds",
        "api_requests_total",
    ):
        assert name in text, name
    assert 'route="/alerts/generate"' in text
    from pydantic import SecretStr

    platform.settings = platform.settings.model_copy(update={"metrics_token": SecretStr("m" * 20)})
    assert client.get("/metrics").status_code == 401
    ok = client.get("/metrics", headers={"Authorization": "Bearer " + "m" * 20})
    assert ok.status_code == 200


def test_evidence_search_and_ask(client: TestClient) -> None:
    """Evidence Explorer search returns scored chunks; /ask keeps only retrieved citations."""
    h = login(client, "auditor")
    res = client.get("/evidence/search", headers=h, params={"q": "cash deposits threshold"})
    assert res.status_code == 200 and res.json()["chunks"]
    ans = client.post(
        "/ask",
        headers=h,
        json={"question": "Why are cash deposits below the reporting threshold a red flag?"},
    ).json()
    assert ans["citations"] and ans["unverified_citations"] == ["x:1:c9"]


def test_user_admin(client: TestClient) -> None:
    """Admins create users (duplicates 409, weak passwords 422); new users can log in."""
    admin = login(client, "admin")
    new = {"username": "alice.k", "password": PASSWORD, "role": "manager"}
    assert client.post("/users", headers=admin, json=new).status_code == 201
    assert client.post("/users", headers=admin, json=new).status_code == 409
    weak = {"username": "bob", "password": "short", "role": "analyst"}
    assert client.post("/users", headers=admin, json=weak).status_code == 422
    assert login(client, "alice.k")


def test_mcp_server_lists_three_tools(tools: Any) -> None:
    """The MCP server exposes the read-only tools."""
    import asyncio

    from argus.api.mcp_server import build_server

    names = {t.name for t in asyncio.run(build_server(tools).list_tools())}
    assert {"get_account_summary", "get_transactions", "search_regulations"} <= names


def test_customers_can_be_onboarded_with_transactions(client: TestClient) -> None:
    """New customers + transactions are ingested together and become rule-visible."""
    admin = login(client, "admin")
    t0 = datetime(2026, 2, 1, 9)
    body = {
        "customers": [
            {
                "account_id": "N1",
                "customer_id": "CN1",
                "name": "New Co",
                "opened_at": "2025-01-01T00:00:00",
            }
        ],
        "transactions": [
            {
                "transaction_id": f"N{i}",
                "sender_account": "CASH",
                "receiver_account": "N1",
                "amount": "9500.00",
                "channel": "cash",
                "timestamp": (t0 + timedelta(hours=10 * i)).isoformat(),
            }
            for i in range(5)
        ],
    }
    resp = client.post("/transactions", headers=admin, json=body).json()
    assert resp == {"received": 5, "inserted": 5, "accounts_inserted": 1}
    created = client.post("/alerts/generate", headers=admin).json()["created"]
    accounts = {client.get(f"/alerts/{a}", headers=admin).json()["account_id"] for a in created}
    assert "N1" in accounts
