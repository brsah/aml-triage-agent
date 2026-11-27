"""API tests (T35-T36) and MCP server smoke test; FakeLLM only."""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from argus.api.app import create_app
from argus.application.tools import Tools
from argus.bootstrap import Runtime
from argus.config import Settings
from argus.domain.models import Alert
from argus.infrastructure.llm import FakeLLM
from tests.test_agent import good_llm_reply

KEY = {"X-API-Key": "dev-key"}


@pytest.fixture
def client(tools: Tools, alert: Alert, settings: Settings) -> TestClient:
    def responder(messages: list[dict[str, str]]) -> str:
        if "Answer the question" in messages[-1]["content"]:
            cite = messages[-1]["content"].split("Allowed citation ids: ")[1].split(",")[0].strip()
            return json.dumps(
                {"answer": "Structuring evades the CTR threshold.", "citations": [cite, "x:1:c9"]}
            )
        return good_llm_reply(messages)

    runtime = Runtime.create(tools, FakeLLM([responder]), settings, [alert])
    return TestClient(create_app(runtime))


def test_t35_health_auth_and_not_found(client: TestClient, alert: Alert) -> None:
    """T35: health is 200 without a key; protected routes need the key (401); unknown alert
    is 404; a bad body is 422."""
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/alerts").status_code == 401
    assert client.get("/alerts", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.post("/alerts/AL-nope/triage", headers=KEY).status_code == 404
    assert (
        client.post("/alerts/AL-nope/decision", headers=KEY, json={"action": "approve"}).status_code
        == 404
    )
    bad = client.post(f"/alerts/{alert.alert_id}/decision", headers=KEY, json={"action": "maybe"})
    assert bad.status_code == 422


def test_t36_triage_then_decision_updates_status(client: TestClient, alert: Alert) -> None:
    """T36: list -> triage (pauses) -> decision (resumes) -> status updated; no double decision."""
    listed = client.get("/alerts", headers=KEY).json()
    assert [a["alert_id"] for a in listed] == [alert.alert_id] and listed[0]["status"] == "new"

    early = client.post(
        f"/alerts/{alert.alert_id}/decision", headers=KEY, json={"action": "approve"}
    )
    assert early.status_code == 409

    tri = client.post(f"/alerts/{alert.alert_id}/triage", headers=KEY)
    assert tri.status_code == 200
    body = tri.json()
    assert body["status"] == "verified" and body["assessment"]["risk_level"] == "high"
    assert body["metrics"]["prompt_tokens"] > 0
    assert client.get("/alerts", headers=KEY).json()[0]["status"] == "awaiting_approval"

    dec = client.post(
        f"/alerts/{alert.alert_id}/decision", headers=KEY, json={"action": "approve", "note": "ok"}
    )
    assert dec.status_code == 200 and dec.json()["action"] == "approve"
    assert dec.json()["prompt_version"]
    assert client.get("/alerts", headers=KEY).json()[0]["status"] == "approved"
    again = client.post(
        f"/alerts/{alert.alert_id}/decision", headers=KEY, json={"action": "reject"}
    )
    assert again.status_code == 409


def test_ask_returns_verified_citations(client: TestClient) -> None:
    """/ask returns an answer whose citations were retrieved; invented ones are dropped."""
    res = client.post(
        "/ask", headers=KEY, json={"question": "What is structuring of cash deposits?"}
    )
    assert res.status_code == 200
    body = res.json()
    assert (
        not body["no_answer"]
        and body["citations"]
        and body["citations"][0].startswith("structuring_guide:")
    )
    assert body["unverified_citations"] == ["x:1:c9"]
    none = client.post("/ask", headers=KEY, json={"question": "pizza recipe"}).json()
    assert none["no_answer"] is True and none["citations"] == []


def test_mcp_server_exposes_three_tools(tools: Tools) -> None:
    """The MCP server exposes exactly the 3 read-only tools and returns structured errors."""
    from mcp import Client

    from argus.api.mcp_server import build_server

    async def run() -> None:
        async with Client(build_server(tools)) as c:
            names = sorted(t.name for t in (await c.list_tools()).tools)
            assert names == ["get_account_summary", "get_transactions", "search_regulations"]
            ok = await c.call_tool("get_account_summary", {"account_id": "A1"})
            assert not ok.is_error and ok.structured_content["customer_name"] == "Maria Garcia"
            rows = await c.call_tool("get_transactions", {"account_id": "A1", "limit": 2})
            assert len(rows.structured_content["result"]) == 2
            missing = await c.call_tool("get_account_summary", {"account_id": "NOPE"})
            assert missing.is_error and "not_found" in missing.content[0].text

    asyncio.run(run())
