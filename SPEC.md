# Argus AI: Agentic Financial Crime Investigation Platform (Spec)

Argus AI ingests financial transactions, generates AML alerts with rule-based and ML-based
detection, investigates alerts with an agentic (LangGraph) workflow, retrieves evidence from
AML regulations and internal policies (RAG), produces explainable and verified
recommendations, requires human approval before any disposition, and runs as a cloud-native,
observable, horizontally scalable system.

This repository evolves the earlier *AML Triage Agent* (spec archived in
`docs/legacy-spec.md`). Its alert rules, LangGraph workflow, evidence gathering,
deterministic verifier, guardrails, and human-approval logic are **refactored, not rewritten**.

---

## 0. Governance (read first)

### 0.1 Invariants carried over from v1 (non-negotiable)
1. **The LLM never creates alerts and never makes the final decision.** Rules (and, from
   Phase 5, the ML scorer) create alerts and scores; only a human approval finalizes.
2. **LLM output is JSON and must pass the deterministic verifier.** After 2 failed retries the
   investigation is marked `unverified` and still shown to the human. Never hide failures.
3. **Ground-truth labels never reach runtime code, tools, prompts, or the agent.** Only
   `eval/` and the offline trainer `ml/train.py` read them. Runtime loads only the trained
   model artifact and label-free features.
4. **Tools are read-only typed Python functions.** No LLM-generated SQL or code execution.
   All database access goes through parameterized SQLAlchemy statements.
5. **Transaction memos and retrieved text are untrusted data**, wrapped in `<untrusted>` tags.
6. **No invented metrics.** README/doc numbers come only from real runs (`eval/report.md`,
   load-test output). Otherwise write `TBD`. Throughput targets (Section 16) are design
   targets until a load test in a real environment measures them.
7. Check current official docs before using a library API; pin tested versions (`uv.lock`).

### 0.2 Decisions (confirmed with the owner, 2026-11-28)
| Topic | Decision |
|---|---|
| Spec handling | This file is the source of truth; work proceeds in phases (0.3), each committed separately (owner asked for the full build in one go). |
| ML labels | Offline `ml/train.py` reads synthetic labels and writes a model artifact; runtime never reads labels. A second, benchmark-only model is trained on the public Tide dataset (HI, CC BY 4.0; downloaded, not committed) into `models/tide/`, and a third on synthetic + Tide data into `models/combined/`; neither replaces the live model automatically. CHASE-AML (CC BY 4.0, not committed) is only a test set (owner approved 2026-12-24). |
| Embeddings | `BAAI/bge-large-en-v1.5` (MIT, 1024-dim) default; unit tests use an offline hashing embedder. |
| LLM | Ollama `qwen2.5:3b` default; OpenAI and Azure OpenAI selectable by config. Unit tests use `FakeLLM`. |
| RAG corpus | 3 public-domain FinCEN documents (downloaded, not committed) + a clearly labelled **sample** internal AML policy for a fictional bank (MIT, committed). FATF stays an optional manual download (© FATF). |
| Package | Python package `argus` (Python 3.12). |

### 0.3 Phases
Each phase ends with `make check` green and is committed separately.

| Phase | Scope |
|---|---|
| 1 | Clean-architecture restructure (`argus` package, Python 3.12); PostgreSQL 16 schema via SQLAlchemy 2 + Alembic; repositories; pgvector store replacing FAISS; recursive chunking; BGE embeddings; sample internal policy. |
| 2 | Six detection rules (adds high-risk geography, abnormal velocity, dormant account); 12-node investigation graph; 4 approval actions; Postgres-backed LangGraph checkpointer; investigations/approvals persisted; OpenAI and Azure OpenAI clients and embeddings. |
| 3 | JWT/OAuth2 password flow, RBAC (admin/analyst/manager/auditor), immutable audit log, rate limiting, full endpoint set (Section 12). |
| 4 | RabbitMQ queue + worker for investigations; Prometheus metrics, OpenTelemetry tracing, JSON logs, Grafana dashboards. |
| 5 | XGBoost risk scoring (offline trainer + runtime scorer, score stored). |
| 6 | Dockerfiles, docker-compose (api, worker, postgres+pgvector, rabbitmq, prometheus, grafana, ollama), GitHub Actions (lint, unit, integration, security scan, build, push, deploy). |
| 7 | React dashboard (7 pages, Section 14). |
| 8 | Terraform: AWS, Azure, OCI (Section 17); Helm chart for OKE/any Kubernetes; manual, environment-gated deploy workflow (migrate before rollout). CI validates all Terraform and lints the chart. |
| 9 | MkDocs documentation site; load tests; README with real numbers. |

### 0.4 Tests
Test docstrings carry ids. T01–T38 are the v1 tests (`docs/legacy-spec.md` Section 7) and stay
green. New tests continue from T39; each phase lists its ids in Section 19. Unit tests use
`FakeLLM` and the hashing embedder and make no network calls. Database tests are marked
`db` and run against a real PostgreSQL 16 + pgvector (CI service container, or a local
server via `ARGUS_TEST_DATABASE_URL`).

---

## 1. Primary objectives
1. Ingest financial transactions. 2. Generate AML alerts. 3. Investigate alerts automatically
using AI agents. 4. Retrieve evidence from regulations. 5. Produce explainable reasoning.
6. Support human review workflow. 7. Persist all data. 8. Run inside Docker. 9. Deploy to AWS,
Azure, and Oracle Cloud. 10. Support scaling and observability. 11. Follow enterprise
software architecture principles.

## 2. Technology stack
Backend Python 3.12 + FastAPI · PostgreSQL 16 · pgvector · SQLAlchemy · Pydantic · LangGraph ·
LLMs: OpenAI, Azure OpenAI, Ollama · Embeddings: OpenAI, BGE · RAG: LangChain (text
splitters) · Prometheus, Grafana, OpenTelemetry · structured JSON logs · RabbitMQ · Docker +
Compose · AWS, Azure, OCI · JWT + OAuth2 · GitHub Actions · Terraform · Pytest · Ruff (lint +
format, Black-compatible) · MyPy · MkDocs.

## 3. Database design (PostgreSQL)
Required columns per table; implementation may add columns needed by the workflow.

- **transactions**: transaction_id, sender_account, receiver_account, amount, currency,
  country, timestamp (+ channel, memo).
- **customers**: customer_id, name, risk_score, country, occupation.
- **accounts** (added: links accounts to customers; needed for dormancy and account age):
  account_id, customer_id, opened_at.
- **alerts**: alert_id, rule_name, severity, status, created_at (+ account_id, hits,
  total_amount, priority).
- **investigations**: investigation_id, alert_id, reasoning, recommendation,
  confidence_score (+ status, assessment, verification, attempts, metrics, timestamps).
- **approvals**: approval_id, investigation_id, analyst, decision, timestamp (+ note).
- **regulation_documents**: document_id, title, source, chunk_text, embedding (+ page,
  doc_type).
- **audit_logs**: event_id, actor, activity, timestamp (+ details). Append-only, enforced
  by a database trigger.

## 4. Alert generation engine
1. **Structuring**: repeated smaller transactions designed to avoid thresholds (e.g. 20 ×
   $9,000 within 24 h → alert).
2. **Rapid pass-through**: funds enter and leave quickly (e.g. receive $100,000, send $99,000
   within 1 h → alert).
3. **Fan-in**: many accounts send to one (e.g. 50 → 1 → alert).
4. **High-risk geography**: transfers involving sanctioned countries.
5. **Abnormal velocity**: large increase in transaction frequency.
6. **Dormant account activity**: inactive account suddenly transacts.

Thresholds live in configuration.

## 5. Machine-learning risk scoring
Features: transaction volume, transaction frequency, risk geography, account age, historical
behavior. Model: XGBoost. Output: 0–100 risk score, stored in the database.

Benchmark: `ml/train.py --source tide` trains on Tide (`ml/tide.py`, a label-free loader) with
owners and time periods kept apart between training and test, and reports the live and Tide
models on both Tide and synthetic data. `--source combined` trains on both and tests all three
models on CHASE-AML (`ml/chase.py`), which no saved model trains on. `--source relative` is an
experiment comparing the live features with relative ones (`argus/ml/relative.py`) by training on two
datasets and testing on the third; it saves a report, not a model.

Shadow mode (owner approved 2026-12-24): with `ARGUS_SHADOW_MODEL_DIR` set (off by default), a
candidate model scores after the live scores are stored and audited. It only logs a summary; it
never writes to the database, changes a response, or reaches investigations, and its failures
are swallowed. `argus shadow-report` compares both models read-only.

## 6. Agentic investigation workflow (LangGraph)
Nodes: 1 Load Alert · 2 Gather Customer History · 3 Retrieve Related Transactions · 4 Search
AML Regulations · 5 Search Internal Policies · 6 Gather Evidence · 7 Risk Assessment · 8 LLM
Reasoning · 9 Hallucination Verification · 10 Recommendation Generation · 11 Human Approval ·
12 Final Decision. Each node is independently testable.

## 7. RAG system
pgvector store holding FinCEN guidance, FATF guidelines (optional, manual), AML compliance
manuals, and internal bank policy documents. Recursive text splitting; BGE-large embeddings.
Question → embedding → pgvector search → relevant chunks → LLM reasoning. Return citations.

## 8. AI output requirements
Every agent response returns: summary, risk assessment, supporting evidence, regulation
citations, confidence score, recommendation.

## 9. Hallucination verification
Deterministic verifier: every claim links to evidence; every evidence item links to a
retrieved source; no unsupported statement. Unsupported reasoning fails the investigation
attempt (retry, then `unverified`).

## 10. Human in the loop
An investigation cannot be finalized until a human acts: `approve`, `reject`, `escalate`,
`request_more_information`. All approval actions are stored, with an audit trail.

## 11. Authorization (RBAC)
Roles: admin (all permissions), analyst (investigate), manager (approve), auditor
(read-only).

## 12. FastAPI endpoints
`POST /transactions` · `POST /alerts/generate` · `GET /alerts` · `GET /alerts/{alert_id}` ·
`POST /investigations/start` · `GET /investigations/{id}` · `POST /approvals` ·
`GET /metrics` · `GET /health`.

## 13. Audit system
Track login, alert creation, investigation, approval, configuration change. Immutable logs.

## 14. Dashboard (React)
Pages: Dashboard, Alerts, Investigations, Evidence Explorer, Approvals, Analytics, Settings.
Dashboard metrics: total/open/closed alerts, average investigation time, risk distribution,
top triggered rules, false-positive rate. Analytics: alert trends, risk trends, investigator
productivity, model accuracy, alert resolution time; interactive charts.

## 15. Observability
Prometheus metrics: `alert_generation_latency`, `investigation_latency`, `llm_latency`,
`token_usage`, `approval_time`, `api_requests_total`. Grafana dashboards. OpenTelemetry
distributed tracing.

## 16. Scalability (design targets)
1000 TPS transaction ingest, 100 concurrent investigations, horizontal API scaling, read
replicas, background job processing, queue-driven workflows.

## 17. Security and cloud deployment
Encryption at rest and in transit (TLS), JWT, secrets manager, rate limiting, input
validation, SQL-injection protection, audit trails, OWASP practices.
Terraform for **AWS** (ECS Fargate, RDS PostgreSQL, ElastiCache, S3), **Azure** (Container
Apps, Azure Database for PostgreSQL, Key Vault), **OCI** (OKE, OCI Database with PostgreSQL,
Object Storage).

## 18. DevOps, testing, structure
CI: lint → unit tests → integration tests → security scan → container build → push →
deploy. Tests: unit, integration, database, agent, API, load; ≥ 90% backend coverage
(target, enforced from the phase where the backend is complete; earlier phases keep ≥ 80%
plus 100% on the verifier).
Layout (clean architecture), each module independently maintainable:

```
src/argus/
  domain/          entities (pydantic), rules, verifier, guardrails, ports (protocols)
  application/     investigation tools, use-case services
  agents/          LangGraph graph, prompts
  rag/             loading, chunking, embedders, vector stores, cited Q&A
  infrastructure/  LLM clients, synthetic data generator
  database/        SQLAlchemy ORM, session, repositories
  auth/            (Phase 3)
  monitoring/      run metrics, Prometheus/OTel (Phase 4)
  api/             FastAPI app, MCP server
  cli.py, config.py, bootstrap.py (composition root)
migrations/        Alembic
ml/  eval/  tests/  terraform/  docker/  frontend/  docs/
```

## 19. Test ids by phase
| Phase | Ids | Covers |
|---|---|---|
| 1 | T39–T48 | ledger ⇄ account view, severity, ORM/migrations, repositories, pgvector retrieval, recursive chunking, audit immutability, ingestion |
| 2 | T49–T60 | geography/velocity/dormant rules, six planted typologies, unsupported-claim check, 12 independent nodes, four approval actions, deterministic risk, citation-safe report, OpenAI/Azure clients, persisted investigations, cross-process resume |
| 3 | T35–T36 (rewritten for JWT), T61–T68, T73 | full endpoint flow, RBAC matrix, four-eyes approvals, login hardening, audit coverage, input validation and security headers, config overrides, analytics, Prometheus metrics, SQL platform stores |
| 4 | T69–T72 | RabbitMQ dispatch and delivery semantics, JSON logs with trace ids, rate limiters, recorded failures |
| 5 | T74–T77 | label-free features, offline training + holdout metrics + runtime scoring, scores used by the agent, scores stored in PostgreSQL |
| 6 | T78–T79 | real RabbitMQ round trip + dead-lettering, Redis rate limit shared across replicas |
| 7 | frontend `src/test/app.test.tsx` | login, dashboard tiles, decision form + four-eyes in the UI, role-based controls, API client auth/errors |
| 9 | T80–T84 | worker consume loop, provider factories and engine, document fetching, logging/tracing/Q&A failure paths, production assembly end to end (db) |
| Deploy | T85–T86 | writable regulations path for read-only containers, idempotent first-admin bootstrap |
| Demo | T87–T89 | read-only public demo account (auditor), idempotent demo investigations (never decided automatically), document index picked up by running API/worker without restart |
| Tide benchmark | T90–T92 | label-free Tide loader without the deposit artefact, owner- and time-separated split, separate artifact and four-way report that never touch the live model |
| Cross-dataset test | T93–T95 | label-free CHASE-AML view limited to the window, stable account sample, combined model with equal source weights tested on all three datasets |
| Relative features | T96–T97 | scale-independent features ranked within one population, leave-one-dataset-out comparison that never trains on the held-out source |
| Shadow mode | T98–T103 | live scores, audit, API and CLI identical with the candidate off, on, broken or crashing; read-only comparison |

Later phases append rows here.
