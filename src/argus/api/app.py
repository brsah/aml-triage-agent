"""FastAPI front end: list alerts, triage (pause for approval), decide, cited Q&A.

Phase 3 replaces the API key with JWT/RBAC and adds the full SPEC Section 12 endpoint set.
"""

from __future__ import annotations

import secrets
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

from argus.agents.graph import NotPausedError
from argus.bootstrap import Runtime, load_runtime
from argus.config import get_settings
from argus.domain.models import Alert, ApprovalInput, AskResponse, Decision, TriageResult
from argus.rag.qa import answer_question


class AlertOut(Alert):
    """Alert plus its workflow status."""

    status: str


class AskIn(BaseModel):
    """Question for /ask."""

    question: str = Field(min_length=3, max_length=500)


def _runtime(request: Request) -> Runtime:
    rt: Runtime | None = request.app.state.runtime
    if rt is None:
        rt = request.app.state.runtime = load_runtime(get_settings())
    return rt


RuntimeDep = Annotated[Runtime, Depends(_runtime)]


def _require_key(rt: RuntimeDep, x_api_key: Annotated[str | None, Header()] = None) -> None:
    if x_api_key is None or not secrets.compare_digest(x_api_key, rt.settings.api_key):
        raise HTTPException(status_code=401, detail="missing or invalid X-API-Key")


def _alert(rt: Runtime, alert_id: str) -> Alert:
    if alert_id not in rt.service.alerts:
        raise HTTPException(status_code=404, detail=f"unknown alert: {alert_id}")
    return rt.service.alerts[alert_id]


def create_app(runtime: Runtime | None = None) -> FastAPI:
    """Build the app; with no runtime, data/index/LLM are loaded lazily from settings."""
    app = FastAPI(title="Argus AI", version="2.0.0.dev0")
    app.state.runtime = runtime
    auth: Any = [Depends(_require_key)]

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/alerts", dependencies=auth)
    def list_alerts(rt: RuntimeDep) -> list[AlertOut]:
        return [
            AlertOut(**a.model_dump(), status=rt.service.alert_status(a.alert_id))
            for a in rt.alerts
        ]

    @app.post("/alerts/{alert_id}/triage", dependencies=auth)
    def triage(alert_id: str, rt: RuntimeDep) -> TriageResult:
        _alert(rt, alert_id)
        return rt.service.triage(alert_id)

    @app.post("/alerts/{alert_id}/decision", dependencies=auth)
    def decide(alert_id: str, body: ApprovalInput, rt: RuntimeDep) -> Decision:
        _alert(rt, alert_id)
        try:
            return rt.service.decide(alert_id, body.action, body.note)
        except NotPausedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/ask", dependencies=auth)
    def ask(body: AskIn, rt: RuntimeDep) -> AskResponse:
        if rt.tools.index is None:
            raise HTTPException(status_code=503, detail="document index not built")
        s = rt.settings
        return answer_question(
            rt.tools.index, rt.llm, body.question, s.retrieve_k, s.no_answer_threshold
        )

    return app
