UV ?= uv
RUN = $(UV) run

.PHONY: setup check lint type test cov docs demo eval serve mcp clean

setup:  ## Install Python 3.11 + pinned deps (uv.lock)
	$(UV) sync --python 3.11

lint:
	$(RUN) ruff check src tests eval
	$(RUN) ruff format --check src tests eval

type:
	$(RUN) mypy

test:
	$(RUN) pytest --cov --cov-report=term --cov-fail-under=80

check: lint type test  ## ruff + mypy + pytest

docs:  ## Download the public regulatory PDFs listed in data/regulations/SOURCES.md
	$(RUN) python -m aml_agent.cli fetch-docs

demo: docs  ## generate -> index -> alerts -> triage the top alert (needs Ollama running)
	$(RUN) aml generate
	$(RUN) aml index
	$(RUN) aml alerts --top 5
	$(RUN) aml triage --top

eval:  ## Real-LLM evaluation -> eval/report.md (local only)
	$(RUN) python -m eval.run_eval

serve:  ## FastAPI on :8000
	$(RUN) uvicorn aml_agent.api:create_app --factory --port 8000

mcp:  ## MCP server over stdio
	$(RUN) python -m aml_agent.mcp_server

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage runs
