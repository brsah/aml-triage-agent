"""Argus AI HTTP API (SPEC Section 12) with JWT/OAuth2 auth, RBAC, audit, and rate limiting.

Only rules create alerts (``POST /alerts/generate``); the agent runs in the background
(``POST /investigations/start`` -> 202); only a manager/admin finalizes (``POST /approvals``),
and never the same person who started the investigation (four-eyes rule).
"""

from __future__ import annotations

import logging
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Annotated, Any

import pandas as pd
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import OAuth2PasswordRequestForm
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from argus.agents.graph import NotPausedError, new_investigation_id
from argus.api.deps import PlatformDep, UserDep, client_ip, require
from argus.api.platform import Platform
from argus.api.schemas import (
    AlertDetail,
    AlertOut,
    ApprovalRequest,
    AskIn,
    ConfigUpdate,
    GenerateAlertsResponse,
    IngestRequest,
    IngestResponse,
    StartInvestigationRequest,
    StartInvestigationResponse,
    TokenResponse,
    UserCreate,
    UserOut,
)
from argus.application.analytics import DashboardMetrics, Trends, dashboard, trends
from argus.application.usecases import (
    CONFIGURABLE,
    FINAL_STATUSES,
    audit_for_demo,
    effective_settings,
    generate_alerts_usecase,
    ingest_usecase,
    observe_decision,
    score_customers,
    update_config,
)
from argus.auth.rbac import Permission, Role
from argus.auth.security import (
    DUMMY_HASH,
    create_access_token,
    hash_password,
    verify_password,
)
from argus.domain.models import (
    AlertRecord,
    AskResponse,
    AuditEvent,
    Decision,
    InvestigationRecord,
    RetrievalResult,
    UserAccount,
)
from argus.monitoring import prometheus as prom
from argus.rag.qa import answer_question

log = logging.getLogger("argus.api")
ACTIVE = frozenset({"investigating", "awaiting_approval"})
ANALYTICS_WINDOW = 10_000

READ = require(Permission.READ)
INGEST = require(Permission.INGEST)
GENERATE = require(Permission.GENERATE_ALERTS)
INVESTIGATE = require(Permission.INVESTIGATE)
APPROVE = require(Permission.APPROVE)
AUDIT = require(Permission.READ_AUDIT)
CONFIG = require(Permission.MANAGE_CONFIG)
USERS = require(Permission.MANAGE_USERS)

AuthorizedUser = Annotated[UserAccount, READ]


def _alert_out(rec: AlertRecord) -> AlertOut:
    return AlertOut(**rec.alert.model_dump(), status=rec.status, created_at=rec.created_at)


def _not_found(what: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{what} not found")


def _paused_at(rec: InvestigationRecord) -> datetime | None:
    if rec.result is None:
        return None
    started = rec.result.metrics.get("started_at")
    total_ms = float(rec.result.metrics.get("total_latency_ms", 0.0))
    if not started:
        return None
    return datetime.fromisoformat(str(started)) + timedelta(milliseconds=total_ms)


def _install_middleware(app: FastAPI, platform: Platform) -> None:
    s = platform.settings
    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    )

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        if len(request_id) > 64 or not request_id.replace("-", "").isalnum():
            request_id = uuid.uuid4().hex
        start = time.perf_counter()
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > s.max_request_bytes:
            response: Response = JSONResponse({"detail": "request too large"}, status_code=413)
        elif request.url.path.startswith(("/health", "/metrics")):
            response = await call_next(request)
        else:
            ip = client_ip(request, s.trust_forwarded_for)
            ok, retry = platform.rate_limiter.hit(f"ip:{ip}", s.rate_limit_per_minute)
            if ok:
                response = await call_next(request)
            else:
                prom.RATE_LIMITED.labels(scope="api").inc()
                response = JSONResponse(
                    {"detail": "rate limit exceeded"},
                    status_code=429,
                    headers={"Retry-After": str(retry)},
                )
        route = request.scope.get("route")
        template = getattr(route, "path", "unmatched")
        prom.API_REQUESTS.labels(request.method, template, str(response.status_code)).inc()
        prom.API_LATENCY.labels(request.method, template).observe(time.perf_counter() - start)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        if s.environment == "production":
            response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
        return response

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse({"detail": "internal server error"}, status_code=500)


def _auth_routes(app: FastAPI) -> None:
    @app.post("/auth/token", tags=["auth"])
    def login(
        request: Request,
        form: Annotated[OAuth2PasswordRequestForm, Depends()],
        platform: PlatformDep,
    ) -> TokenResponse:
        """OAuth2 password flow -> short-lived JWT. Rate limited per client and username."""
        s = platform.settings
        ip = client_ip(request, s.trust_forwarded_for)
        username = form.username.strip().lower()[:100]
        ok, retry = platform.rate_limiter.hit(
            f"login:{ip}:{username}", s.login_rate_limit_per_minute
        )
        if not ok:
            prom.RATE_LIMITED.labels(scope="login").inc()
            raise HTTPException(429, "too many login attempts", headers={"Retry-After": str(retry)})
        user = platform.users.get(username)
        valid = verify_password(form.password, user.password_hash if user else DUMMY_HASH)
        if user is None or not valid or not user.is_active:
            prom.LOGINS.labels(outcome="failure").inc()
            platform.audit.append(username, "login", {"outcome": "failure", "ip": ip})
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="incorrect username or password",
                headers={"WWW-Authenticate": "Bearer"},
            )
        token, ttl = create_access_token(user.username, Role(user.role), s)
        prom.LOGINS.labels(outcome="success").inc()
        platform.audit.append(user.username, "login", {"outcome": "success", "ip": ip})
        return TokenResponse(access_token=token, expires_in=ttl, role=Role(user.role))

    @app.get("/auth/me", tags=["auth"])
    def me(user: UserDep) -> UserOut:
        """The authenticated user."""
        return UserOut(**user.model_dump())

    @app.post("/users", status_code=201, tags=["admin"])
    def create_user(
        body: UserCreate, platform: PlatformDep, admin: Annotated[UserAccount, USERS]
    ) -> UserOut:
        """Create a user (admin)."""
        try:
            user = platform.users.create(
                body.username, body.role.value, hash_password(body.password)
            )
        except ValueError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        platform.audit.append(
            admin.username,
            "configuration_change",
            {"event": "user_created", "username": user.username, "role": user.role},
        )
        return UserOut(**user.model_dump())

    @app.get("/users", tags=["admin"])
    def list_users(platform: PlatformDep, _: Annotated[UserAccount, USERS]) -> list[UserOut]:
        """All users (admin)."""
        return [UserOut(**u.model_dump()) for u in platform.users.list()]


def _alert_routes(app: FastAPI) -> None:
    @app.post("/transactions", tags=["ingest"])
    def ingest(
        body: IngestRequest, platform: PlatformDep, user: Annotated[UserAccount, INGEST]
    ) -> IngestResponse:
        """Ingest a batch of ledger transactions (and optionally customers)."""
        if len(body.transactions) > platform.settings.max_ingest_batch:
            raise HTTPException(413, f"at most {platform.settings.max_ingest_batch} per batch")
        tx = pd.DataFrame([t.model_dump() for t in body.transactions])
        customers = (
            pd.DataFrame([c.model_dump() for c in body.customers]).rename(
                columns={"name": "customer_name"}
            )
            if body.customers
            else None
        )
        n_acc, n_tx = ingest_usecase(platform.ledger, platform.audit, tx, customers, user.username)
        return IngestResponse(received=len(tx), inserted=n_tx, accounts_inserted=n_acc)

    @app.post("/alerts/generate", tags=["alerts"])
    def generate(
        platform: PlatformDep, user: Annotated[UserAccount, GENERATE]
    ) -> GenerateAlertsResponse:
        """Run every detection rule (with admin overrides) and persist new alerts."""
        s = effective_settings(platform.settings, platform.config.get_all())
        created = generate_alerts_usecase(
            platform.ledger, platform.alerts, platform.audit, s, user.username
        )
        return GenerateAlertsResponse(created=created)

    @app.get("/alerts", tags=["alerts"])
    def list_alerts(
        platform: PlatformDep,
        _: AuthorizedUser,
        status_: Annotated[str | None, Query(alias="status", max_length=32)] = None,
        severity: Annotated[str | None, Query(pattern="^(low|medium|high)$")] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> list[AlertOut]:
        """Alerts by priority, filterable by status and severity."""
        return [_alert_out(r) for r in platform.alerts.list(status_, severity, limit, offset)]

    @app.get("/alerts/{alert_id}", tags=["alerts"])
    def get_alert(alert_id: str, platform: PlatformDep, _: AuthorizedUser) -> AlertDetail:
        """One alert with its latest investigation."""
        rec = platform.alerts.get(alert_id)
        if rec is None:
            raise _not_found("alert")
        latest = platform.investigations.latest_for_alert(alert_id)
        return AlertDetail(**_alert_out(rec).model_dump(), latest_investigation=latest)


def _investigation_routes(app: FastAPI) -> None:
    @app.post("/investigations/start", status_code=202, tags=["investigations"])
    def start(
        body: StartInvestigationRequest,
        platform: PlatformDep,
        user: Annotated[UserAccount, INVESTIGATE],
    ) -> StartInvestigationResponse:
        """Queue an agent investigation; poll ``GET /investigations/{id}`` for the result."""
        rec = platform.alerts.get(body.alert_id)
        if rec is None:
            raise _not_found("alert")
        if rec.status in ACTIVE or rec.status in FINAL_STATUSES - {"pending_information"}:
            raise HTTPException(status.HTTP_409_CONFLICT, f"alert is {rec.status}")
        inv_id = new_investigation_id()
        platform.investigations.create(inv_id, body.alert_id, user.username)
        try:
            platform.dispatcher.dispatch(inv_id, body.alert_id, user.username)
        except Exception as exc:
            platform.investigations.fail(inv_id, f"dispatch failed: {type(exc).__name__}")
            raise HTTPException(503, "investigation queue unavailable") from exc
        current = platform.investigations.get(inv_id)
        return StartInvestigationResponse(
            investigation_id=inv_id,
            alert_id=body.alert_id,
            status=current.status if current else "running",
        )

    @app.get("/investigations", tags=["investigations"])
    def list_investigations(
        platform: PlatformDep,
        _: AuthorizedUser,
        status_: Annotated[str | None, Query(alias="status", max_length=32)] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> list[InvestigationRecord]:
        """Newest investigations first."""
        return platform.investigations.list(limit=limit, status=status_)

    @app.get("/investigations/{investigation_id}", tags=["investigations"])
    def get_investigation(
        investigation_id: str, platform: PlatformDep, _: AuthorizedUser
    ) -> InvestigationRecord:
        """Status, explainable report, verification, and decisions of one investigation."""
        rec = platform.investigations.get(investigation_id)
        if rec is None:
            raise _not_found("investigation")
        return rec

    @app.post("/approvals", tags=["approvals"])
    def approve(
        body: ApprovalRequest, platform: PlatformDep, user: Annotated[UserAccount, APPROVE]
    ) -> Decision:
        """Record approve / reject / escalate / request_more_information (four-eyes)."""
        rec = platform.investigations.get(body.investigation_id)
        if rec is None:
            raise _not_found("investigation")
        if rec.started_by == user.username:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, "four-eyes rule: you started this investigation"
            )
        try:
            decision = platform.service.decide(
                rec.alert_id,
                body.decision,
                body.note,
                thread_id=rec.investigation_id,
                analyst=user.username,
            )
        except NotPausedError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        observe_decision(decision, _paused_at(rec))
        return decision


def _platform_routes(app: FastAPI) -> None:
    @app.get("/audit", tags=["audit"])
    def audit_log(
        platform: PlatformDep,
        user: Annotated[UserAccount, AUDIT],
        activity: Annotated[str | None, Query(max_length=64)] = None,
        actor: Annotated[str | None, Query(max_length=200)] = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    ) -> list[AuditEvent]:
        """Immutable audit trail (auditor/admin). The demo account gets it without visitors'
        addresses and login names."""
        demo = platform.settings.demo_username
        if not demo or user.username != demo:
            return platform.audit.recent(limit, activity, actor)
        # Filter by actor after hiding names, so the filter cannot confirm a hidden one.
        events = audit_for_demo(platform.audit.recent(1000, activity), demo)
        return [e for e in events if actor is None or e.actor == actor][:limit]

    @app.get("/config", tags=["config"])
    def get_config(platform: PlatformDep, _: AuthorizedUser) -> dict[str, Any]:
        """Effective values of the configurable settings and the stored overrides."""
        overrides = platform.config.get_all()
        eff = effective_settings(platform.settings, overrides)
        return {"effective": {k: getattr(eff, k) for k in CONFIGURABLE}, "overrides": overrides}

    @app.put("/config", tags=["config"])
    def put_config(
        body: ConfigUpdate, platform: PlatformDep, admin: Annotated[UserAccount, CONFIG]
    ) -> dict[str, Any]:
        """Change one rule threshold (admin); audited as a configuration change."""
        try:
            value = update_config(
                platform.config, platform.audit, body.key, body.value, admin.username
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"key": body.key, "value": value}

    @app.get("/evidence/search", tags=["evidence"])
    def search_evidence(
        platform: PlatformDep,
        _: AuthorizedUser,
        q: Annotated[str, Query(min_length=3, max_length=500)],
        doc_type: Annotated[str | None, Query(pattern="^(regulation|policy)$")] = None,
        k: Annotated[int, Query(ge=1, le=10)] = 5,
    ) -> RetrievalResult:
        """Semantic search over regulations and internal policies (Evidence Explorer)."""
        if platform.index is None:
            raise HTTPException(503, "document index not built")
        return platform.tools.search_regulations(q, k, doc_type)

    @app.post("/ask", tags=["evidence"])
    def ask(body: AskIn, platform: PlatformDep, _: AuthorizedUser) -> AskResponse:
        """Cited answer from regulations and policies (citations always retrieved)."""
        if platform.index is None:
            raise HTTPException(503, "document index not built")
        s = platform.settings
        return answer_question(
            platform.index, platform.llm, body.question, s.retrieve_k, s.no_answer_threshold
        )

    @app.get("/model", tags=["risk"])
    def model_info(platform: PlatformDep, _: AuthorizedUser) -> dict[str, Any]:
        """Metadata and holdout metrics of the loaded risk model."""
        if platform.scorer is None:
            raise _not_found("risk model")
        meta: dict[str, Any] = platform.scorer.meta.model_dump()
        return meta

    @app.post("/risk/score", tags=["risk"])
    def score(platform: PlatformDep, user: Annotated[UserAccount, GENERATE]) -> dict[str, Any]:
        """Re-score every customer with the XGBoost model (0-100, stored on the customer)."""
        if platform.scorer is None:
            raise HTTPException(503, "risk model not trained; run `make train`")
        scores = score_customers(
            platform.ledger,
            platform.scorer,
            platform.audit,
            platform.settings,
            user.username,
            platform.shadow,
        )
        return {"model_version": platform.scorer.meta.version, "customers_scored": len(scores)}

    @app.get("/analytics/dashboard", tags=["analytics"])
    def analytics_dashboard(platform: PlatformDep, _: AuthorizedUser) -> DashboardMetrics:
        """Headline dashboard metrics."""
        return dashboard(
            platform.alerts.list(limit=ANALYTICS_WINDOW),
            platform.investigations.list(limit=ANALYTICS_WINDOW),
        )

    @app.get("/analytics/trends", tags=["analytics"])
    def analytics_trends(
        platform: PlatformDep,
        _: AuthorizedUser,
        days: Annotated[int, Query(ge=1, le=365)] = 30,
    ) -> Trends:
        """Daily alert/risk/resolution series and investigator productivity."""
        return trends(
            platform.alerts.list(limit=ANALYTICS_WINDOW),
            platform.investigations.list(limit=ANALYTICS_WINDOW),
            days,
        )


def _ops_routes(app: FastAPI) -> None:
    @app.get("/health", tags=["ops"])
    def health() -> dict[str, str]:
        """Liveness: the process is serving."""
        return {"status": "ok"}

    @app.get("/health/ready", tags=["ops"])
    def ready(platform: PlatformDep) -> JSONResponse:
        """Readiness: dependencies (database) reachable."""
        try:
            ok = platform.ready()
        except Exception:
            ok = False
        return JSONResponse(
            {"status": "ready" if ok else "unavailable"}, status_code=200 if ok else 503
        )

    @app.get("/metrics", tags=["ops"], include_in_schema=False)
    def metrics(request: Request, platform: PlatformDep) -> Response:
        """Prometheus exposition; requires a bearer token when ``metrics_token`` is set."""
        token = platform.settings.metrics_token
        if token is not None:
            given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
            if not secrets.compare_digest(given, token.get_secret_value()):
                raise HTTPException(status.HTTP_401_UNAUTHORIZED, "metrics token required")
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


def create_app(platform: Platform | None = None) -> FastAPI:
    """Build the app; with no platform, wire PostgreSQL/pgvector/LLM from settings."""
    production_entry = platform is None
    if platform is None:
        from argus.bootstrap import load_platform
        from argus.config import get_settings
        from argus.monitoring.logging import configure_logging
        from argus.monitoring.tracing import configure_tracing

        settings = get_settings()
        configure_logging("argus-api", settings.log_level, settings.json_logs)
        configure_tracing("argus-api", settings.otel_endpoint, settings.environment)
        platform = load_platform(settings)
    prod = platform.settings.environment == "production"
    app = FastAPI(
        title="Argus AI",
        version="2.0.0",
        description="Agentic financial crime investigation platform",
        docs_url=None if prod else "/docs",
        redoc_url=None,
        openapi_url=None if prod else "/openapi.json",
    )
    app.state.platform = platform
    _install_middleware(app, platform)
    _ops_routes(app)
    _auth_routes(app)
    _alert_routes(app)
    _investigation_routes(app)
    _platform_routes(app)
    app.router.add_event_handler("shutdown", platform.close)
    if production_entry and platform.settings.otel_endpoint:
        from argus.monitoring.tracing import instrument_fastapi

        instrument_fastapi(app)
    return app
