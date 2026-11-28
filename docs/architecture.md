# Architecture

```mermaid
flowchart LR
  subgraph Ingest
    FEED[Core banking feed] -->|POST /transactions| API
  end
  subgraph Detect
    API -->|POST /alerts/generate| RULES[6 deterministic rules]
    ML[XGBoost risk score] -->|customers.risk_score| PG
    RULES --> PG[(PostgreSQL 16 + pgvector)]
  end
  subgraph Investigate
    API -->|POST /investigations/start 202| MQ[[RabbitMQ quorum queue]]
    MQ --> W[Worker: LangGraph agent]
    W -->|read-only tools| PG
    W -->|RAG| PG
    W -->|JSON assessment| LLM[Ollama / OpenAI / Azure OpenAI]
    W -->|checkpoints| PG
  end
  subgraph Decide
    UI[React dashboard] --> API
    API -->|POST /approvals four-eyes| W
  end
  API & W -->|metrics| PROM[Prometheus] --> GRAF[Grafana]
  API & W -->|OTLP traces| OTEL[OTel collector]
  API -->|rate limits| REDIS[(Redis)]
```

## Layers (clean architecture)

| Package | Responsibility | Depends on |
|---|---|---|
| `argus.domain` | Entities, rules, verifier, guardrails, deterministic risk, report, ports (protocols) | `argus.config` only |
| `argus.application` | Read-only tools, use cases (ingest, generate, score, config), in-memory adapters, analytics | domain |
| `argus.agents` | LangGraph graph (12 nodes), prompts, investigation service | domain, application |
| `argus.rag` | Loading, recursive chunking, embedders, in-memory vector store, cited Q&A | domain |
| `argus.ml` | Label-free features, runtime scorer | domain |
| `argus.database` | SQLAlchemy ORM, repositories, pgvector store, SQL implementations of every port | domain |
| `argus.infrastructure` | LLM clients, RabbitMQ transport, synthetic generator | domain |
| `argus.auth` | Password hashing, JWT, RBAC matrix | config |
| `argus.monitoring` | Prometheus metrics, OpenTelemetry tracing, JSON logging, run metrics | - |
| `argus.api` | FastAPI app, dependencies, schemas, rate limiter, MCP server | everything via ports |
| `argus.bootstrap` | Composition root: the only place that picks concrete implementations | all |

Every port (`AlertStore`, `LedgerStore`, `InvestigationStore`, `AuditSink`, `UserStore`,
`ConfigStore`, `VectorStore`, `TransactionSource`, `LLMClient`, `InvestigationDispatcher`) has
an in-memory implementation used by the unit tests and a PostgreSQL/RabbitMQ implementation
used in deployment. The API test suite therefore runs the real HTTP layer with no database.

## Data model

The ledger stores transactions as `sender_account -> receiver_account` (SPEC Section 3).
Rules and tools work on an *account view* (one row per internal account per transaction,
with `direction` and `counterparty`); `domain.ledger` converts both ways, and a test proves
the round trip is lossless and rule-equivalent.

Tables: `transactions`, `customers`, `accounts`, `alerts`, `investigations`, `approvals`,
`regulation_documents` (pgvector, HNSW cosine index), `audit_logs` (append-only, enforced by a
database trigger), `users`, `system_config`. LangGraph's checkpoint tables are created by
`argus db-upgrade`. Migrations live in `migrations/versions` (Alembic).

## Request lifecycle of an investigation

1. An analyst calls `POST /investigations/start`. The API writes an `investigations` row
   (`running`), sets the alert to `investigating`, audits it, and publishes a persistent,
   confirmed message to RabbitMQ (trace context included). It returns `202`.
2. A worker consumes the message (manual ack, prefetch 1), runs the graph to the
   `human_approval` interrupt, and stores the result. Checkpoints are in PostgreSQL, so any
   API replica can resume it later.
3. A manager (not the starter) calls `POST /approvals`. The graph resumes into
   `final_decision`; the approval row, investigation status, alert status, and audit event
   are written in one transaction.

## Scalability design

| Concern | Mechanism |
|---|---|
| Ingest throughput | Batched `INSERT ... ON CONFLICT DO NOTHING` (5,000 rows per statement), idempotent by transaction id, up to 1,000 transactions per request |
| Concurrent investigations | Stateless workers scaled on queue depth (ECS target tracking, KEDA on Azure, HPA on OKE); LLM calls never block API threads |
| API horizontal scaling | Stateless API; JWT auth; rate limits shared through Redis; Postgres checkpointer |
| Read load | RDS / Flexible Server read replicas and the OCI second node for reporting |
| Back-pressure | `prefetch`, quorum queue `x-delivery-limit`, dead-letter queue |

The SPEC targets (1000 TPS ingest, 100 concurrent investigations) are **design targets**.
Measured throughput: **TBD** until `loadtest/locustfile.py` runs against a staging stack.
