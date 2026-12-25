# Argus AI: Agentic Financial Crime Investigation Platform

Argus ingests transactions, raises AML alerts with six deterministic rules and an XGBoost risk
score, and investigates each alert with a 12-node LangGraph agent. The agent gathers evidence
through read-only tools, retrieves cited guidance from regulations and internal policy
(pgvector RAG), and drafts an explainable recommendation. A deterministic verifier blocks
hallucinated claims, and **a human (never the same person who started it) decides every case**.

```mermaid
flowchart LR
  T[Transactions] -->|POST /transactions| PG[(PostgreSQL 16 + pgvector)]
  PG --> R[6 rules] --> A[Alerts]
  PG --> X[XGBoost score]
  A -->|POST /investigations/start| Q[[RabbitMQ]] --> W[Worker: LangGraph]
  W --> N1[history, transactions] --> N2[regulations + policies RAG] --> N3[deterministic risk]
  N3 --> L[LLM JSON] --> V{verifier}
  V -- fail, retries left --> L
  V -- pass / unverified --> REP[report] --> H[human approval: approve / reject / escalate / more info]
  UI[React dashboard] --> API[FastAPI + JWT/RBAC] --> Q
  API & W --> O[Prometheus / Grafana / OpenTelemetry]
```

> Synthetic data and a fictional sample policy. This demonstrates engineering for a controlled,
> auditable AI workflow; it is not legal or compliance advice.

## What is in the repository

| Area | Implementation |
|---|---|
| Backend | Python 3.12, FastAPI, SQLAlchemy 2, Alembic, pydantic v2, clean architecture (`src/argus`) |
| Detection | Structuring, rapid pass-through, fan-in, high-risk geography, abnormal velocity, dormant account; runtime-adjustable thresholds (audited) |
| ML | XGBoost on label-free features; offline trainer (`ml/train.py`); 0-100 score stored per customer |
| Agent | LangGraph, 12 independently testable nodes, Postgres checkpointer, interrupt-based human approval |
| RAG | pgvector (HNSW, cosine), recursive splitting (LangChain), BGE-large (or OpenAI/Azure embeddings), citations `doc:page:chunk` |
| LLMs | Ollama (default), OpenAI, Azure OpenAI; JSON-schema outputs with enum-constrained ids |
| Verification | Deterministic checks: schema, retrieved citations only, known transactions, grounded amounts (±1%), no guilt claims, every claim supported |
| Security | OAuth2 + JWT, Argon2id, RBAC (admin/analyst/manager/auditor), four-eyes approvals, append-only audit (DB trigger), rate limiting (Redis), strict validation, security headers |
| Async | RabbitMQ quorum queue + DLQ, confirmed persistent publishes, idempotent workers |
| Observability | Prometheus metrics (spec names), Grafana dashboard + alert rules, OpenTelemetry traces, JSON logs |
| Frontend | React 19 + TypeScript: Dashboard, Alerts, Investigations, Evidence Explorer, Approvals, Analytics, Settings |
| Delivery | Dockerfiles, docker-compose (12 services), GitHub Actions (lint, unit, integration, frontend, security scans, IaC validation, docs, image build/scan/push with SBOM), deploy workflow |
| Cloud | Terraform for AWS (ECS Fargate, RDS, ElastiCache, Amazon MQ, S3, WAF), Azure (Container Apps, PostgreSQL Flexible, Key Vault, Redis), OCI (OKE, PostgreSQL, OCI Cache, Object Storage, Vault) + Helm chart |
| Free demo | One Oracle Cloud Always Free Arm VM: docker compose + Caddy HTTPS + Ollama, read-only demo login ([guide](docs/deployment.md#free-public-demo-oracle-cloud-always-free-deployoracle-free)) |
| Docs | MkDocs site in `docs/` (`make site`) |

## Quick start

```bash
docker compose up -d --build
docker compose exec ollama ollama pull qwen2.5:3b
docker compose exec api argus fetch-docs && docker compose exec api argus generate
docker compose exec api argus score && docker compose exec api argus index
docker compose exec -e ARGUS_NEW_USER_PASSWORD='<12+ chars>' api argus create-user maria --role analyst
docker compose exec -e ARGUS_NEW_USER_PASSWORD='<12+ chars>' api argus create-user omar --role manager
# Dashboard http://localhost:8080 · API docs http://localhost:8000/docs · Grafana http://localhost:3000
```

Local development, the CLI, and the test databases are covered in
[docs/getting-started.md](docs/getting-started.md).

## Quality gates

```bash
make check                 # ruff, mypy --strict, pytest (FakeLLM, no network)
cd frontend && npm run lint && npm run typecheck && npm test && npm run build
```

CI additionally runs the PostgreSQL/pgvector, RabbitMQ, and Redis integration tests with a 90%
backend coverage gate (the verifier is held at 100%), Bandit, pip-audit, Gitleaks, Trivy,
`terraform validate` for all three clouds, `helm lint`, and a strict docs build. Test ids
T01–T84 are listed in [SPEC.md](SPEC.md) Section 19.

## Results

Every number here comes from a real run. Where no run exists yet, the value is **TBD**.

| What | Result | Source |
|---|---|---|
| Argus agent evaluation (6 rules, BGE + pgvector, prompt v4) | **TBD**: run `make eval` | `eval/report.md` |
| Throughput vs. 1000 TPS / 100 concurrent investigation targets | **TBD**: run `loadtest/locustfile.py` on staging | `loadtest/results*.csv` |
| Risk model holdout (synthetic, unseen seed) | ROC AUC 1.0, AP 1.0 (expected on synthetic data, see caveat) | `models/report.md` |
| Same live model on public Tide data | ROC AUC 0.45, AP 0.11 (guessing: 0.09); a Tide-trained benchmark model reaches 0.81 / 0.39 | `models/tide/report.md` |
| Cross-dataset test on unseen CHASE-AML | No model generalises: ROC AUC 0.02 live, 0.48 Tide, 0.07 combined | `models/combined/report.md` |
| Experiment: relative features on an unseen dataset (not live) | ROC AUC 0.91 synthetic, 0.71 Tide, 0.99 CHASE-AML (absolute features: 0.57, 0.60, 0.07) | `models/relative/report.md` |
| v1 pipeline evaluation (2026-11-04, `qwen2.5:3b`, 28 alerts) | Rule precision/recall 64.3% / 75.0%; retrieval Hit@3 86.7%; first-pass verifier failure 53.6%, unverified after retries 3.6%; **injection success 50.0%**; p50 latency 75.1 s | `eval/report.md` (v1) |

The v1 results show why the design looks the way it does. The verifier-plus-retry loop is
what makes the small model usable. Prompt injection through transaction memos is the main
residual risk, which is why flags are surfaced, the deterministic risk is shown next to the
LLM's, and no case closes without a human. Details are in
[docs/testing.md](docs/testing.md) and [docs/agent.md](docs/agent.md).

## Design decisions

1. **Rules and models raise alerts; the LLM only explains.** Alerts must be reproducible and
   auditable.
2. **Verify instead of trusting.** Constrained decoding is the first line of defence and
   deterministic code the second. Failing outputs are retried, then flagged `unverified`,
   never hidden.
3. **A human decides, and not alone.** The four-eyes rule is enforced at the API, and every
   action is in an append-only audit trail.
4. **Ports and adapters.** Every external dependency sits behind a protocol with an in-memory
   twin, so the HTTP layer, agent, and use cases are tested without infrastructure.
5. **Queue-driven investigations.** The API never blocks on an LLM. Workers scale on queue
   depth, and a Postgres checkpointer lets any replica resume any case.

## Limitations

- Synthetic data: detection and model metrics show trade-offs, not real-world performance.
- No cloud deployment from this repository has been applied to a real account; the Terraform
  is validated, not battle-tested. Azure needs an external managed RabbitMQ for production.
- The verifier cannot catch fabricated non-numeric claims. Prompt injection remains a
  measured risk (see Results).
- The BGE no-answer threshold is provisional until the next evaluation run.

Licensed MIT. The previous single-service version is specified in
[docs/legacy-spec.md](docs/legacy-spec.md).
