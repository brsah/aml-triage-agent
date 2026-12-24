UV ?= uv
RUN = $(UV) run
COMPOSE ?= docker compose

.PHONY: setup check lint type test test-db cov docs demo train train-tide train-combined train-relative train-shadow eval serve worker mcp db-up db-down migrate site load clean

setup:  ## Install Python 3.12 + pinned deps (uv.lock)
	$(UV) sync --python 3.12

lint:
	$(RUN) ruff check src tests eval ml migrations loadtest
	$(RUN) ruff format --check src tests eval ml migrations loadtest

type:
	$(RUN) mypy

test:  ## unit tests (DB tests skip unless ARGUS_TEST_DATABASE_URL is set)
	$(RUN) pytest --cov --cov-report=term --cov-fail-under=80

test-db:  ## only the PostgreSQL integration tests
	$(RUN) pytest -m db

check: lint type test  ## ruff + mypy + pytest

db-up:  ## local PostgreSQL 16 + pgvector (and RabbitMQ) via docker compose
	$(COMPOSE) up -d postgres rabbitmq

db-down:
	$(COMPOSE) down

migrate:  ## apply Alembic migrations to ARGUS_DATABASE_URL
	$(RUN) alembic upgrade head

docs:  ## Download the public regulatory PDFs listed in data/regulations/SOURCES.md
	$(RUN) argus fetch-docs

demo: docs migrate  ## generate -> index -> alerts -> triage the top alert (needs Postgres + Ollama)
	$(RUN) argus generate
	$(RUN) argus score
	$(RUN) argus index
	$(RUN) argus alerts --top 5
	$(RUN) argus triage --top

train:  ## Train the XGBoost risk model on synthetic data -> models/
	$(RUN) python -m ml.train --out models

train-tide:  ## Train on the public Tide dataset (0.9 GB download) -> models/tide/ (not live)
	$(RUN) python -m ml.train --source tide

train-combined:  ## Train on synthetic + Tide, test on CHASE-AML (0.9 GB download) -> models/combined/ (not live)
	$(RUN) python -m ml.train --source combined

train-relative:  ## Experiment: absolute vs relative features across datasets -> models/relative/report.md
	$(RUN) python -m ml.train --source relative

train-shadow:  ## Train the shadow-mode candidate (relative features) -> models/shadow/ (not live)
	$(RUN) python -m ml.train --source shadow

eval:  ## Real-LLM evaluation -> eval/report.md (local only)
	$(RUN) python -m eval.run_eval

serve:  ## FastAPI on :8000
	$(RUN) uvicorn argus.api.app:create_app --factory --port 8000

worker:  ## RabbitMQ investigation worker
	$(RUN) argus worker

mcp:  ## MCP server over stdio
	$(RUN) python -m argus.api.mcp_server

site:  ## Build the MkDocs documentation site -> site/
	NO_MKDOCS_2_WARNING=1 uvx --with mkdocs-material mkdocs build --strict

load:  ## Locust load test against $$HOST (staging only)
	uvx locust -f loadtest/locustfile.py --host $(HOST)

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage runs
