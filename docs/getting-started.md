# Getting started

## Option A: full stack with Docker Compose

Requirements: Docker with Compose v2, about 12 GB of free memory (Ollama plus the BGE embedder).

```bash
docker compose up -d --build                     # postgres, rabbitmq, redis, migrate, api, workers, ...
docker compose exec ollama ollama pull qwen2.5:3b
docker compose exec api argus fetch-docs         # public-domain FinCEN PDFs
docker compose exec api argus generate           # synthetic customers + transactions -> alerts
docker compose exec api argus score              # XGBoost risk scores (model in models/)
docker compose exec api argus index              # regulations + sample policy -> pgvector
docker compose exec -e ARGUS_NEW_USER_PASSWORD='<12+ chars>' api argus create-user admin --role admin
docker compose exec -e ARGUS_NEW_USER_PASSWORD='<12+ chars>' api argus create-user maria --role analyst
docker compose exec -e ARGUS_NEW_USER_PASSWORD='<12+ chars>' api argus create-user omar --role manager
```

| URL | What |
|---|---|
| http://localhost:8080 | Dashboard (sign in as `maria`, start an investigation; sign in as `omar` to decide) |
| http://localhost:8000/docs | OpenAPI (disabled when `ARGUS_ENVIRONMENT=production`) |
| http://localhost:3000 | Grafana (provisioned "Argus AI - Platform overview") |
| http://localhost:9090 | Prometheus (with alert rules) |
| http://localhost:16686 | Jaeger traces |
| http://localhost:15672 | RabbitMQ management |

## Option B: develop locally

```bash
make setup             # uv sync (Python 3.12, pinned by uv.lock)
make db-up             # postgres + rabbitmq + redis from compose
make migrate           # alembic upgrade head (or: uv run argus db-upgrade)
make check             # ruff + mypy --strict + pytest
make serve             # API on :8000 (ARGUS_DISPATCH_MODE=inline runs investigations in-process)
cd frontend && npm ci && npm run dev   # dashboard on :5173
```

The database tests run when `ARGUS_TEST_DATABASE_URL` points at a disposable PostgreSQL 16 +
pgvector database whose name ends in `_test` (the compose Postgres creates `argus_test`):

```bash
export ARGUS_TEST_DATABASE_URL=postgresql+psycopg://argus:argus@localhost:5432/argus_test
export ARGUS_TEST_RABBITMQ_URL=amqp://argus:argus@localhost:5672/
export ARGUS_TEST_REDIS_URL=redis://localhost:6379/0
uv run pytest            # unit + db + integration
```

## CLI reference

| Command | Purpose |
|---|---|
| `argus db-upgrade` | Alembic migrations + LangGraph checkpoint tables |
| `argus create-user NAME --role R` | Create a user (password from prompt or `ARGUS_NEW_USER_PASSWORD`) |
| `argus fetch-docs` | Download the public FinCEN documents |
| `argus generate` | Synthetic data into PostgreSQL, then rules -> alerts (labels to `data/generated/` for eval/ml only) |
| `argus score` | Score every customer with the trained XGBoost model |
| `argus shadow-report` | Compare the live model with the shadow candidate (read-only) |
| `argus index` | Chunk + embed regulations and policies into pgvector |
| `argus alerts [--status S]` | List alerts by priority |
| `argus triage [ALERT] --reviewer U` | Investigate one alert in the terminal and record a decision by a different reviewer |
| `argus ask "question"` | Cited Q&A over regulations and policies |
| `argus worker` | Consume the RabbitMQ investigation queue |
| `argus eval` | Real-LLM evaluation -> `eval/report.md` |
