# Testing and evaluation

## Test suite

| Layer | Where | Runs |
|---|---|---|
| Unit (domain, rules, verifier, agent nodes, API over in-memory ports) | `tests/` | Always; FakeLLM + hashing embedder, no network |
| Database (`db` marker) | `tests/test_database.py` | CI (PostgreSQL 16 + pgvector service) or locally with `ARGUS_TEST_DATABASE_URL` |
| Integration (`integration` marker) | `tests/test_integration_services.py` | CI (RabbitMQ + Redis services) |
| Agent | `tests/test_agent.py`, `tests/test_workflow.py` | Always |
| API | `tests/test_api.py`, `tests/test_platform_infra.py` | Always |
| Frontend | `frontend/src/test` (Vitest + Testing Library) | CI |
| Infrastructure | `terraform validate` (3 clouds), `helm lint` | CI |
| Load | `loadtest/locustfile.py` (Locust) | Manually against staging |

Test ids T01–T84 are listed in `SPEC.md` Section 19. Coverage gates: unit job ≥ 80% with
`verifier.py` at 100%; full suite with services ≥ 90% backend coverage (SPEC Section 18).

## Evaluation

`make eval` runs the real LLM over generated data and writes `eval/report.md`: rule
precision/recall against planted labels, retrieval Hit@3 and no-answer accuracy, verifier
first-pass and final unverified rates, prompt-injection success rate, name-swap bias flips,
latency, and tokens.

### Last real run (v1 pipeline)

These numbers were measured on **2026-11-04 with the v1 pipeline** (3 rules, FAISS +
MiniLM, prompt v3, `qwen2.5:3b` on CPU, 28 alerts). They are kept for reference; the Argus
pipeline (6 rules, pgvector + BGE-large, prompt v4, 12-node graph) has **not been
re-evaluated yet: TBD** until `make eval` runs again.

| Metric (v1) | Value |
|---|---|
| Rule detection precision / recall | 64.3% / 75.0% |
| Retrieval Hit@3 (15 answerable questions) | 86.7% |
| No-answer accuracy (20 questions) | 90.0% |
| First attempt fails the verifier | 53.6% |
| Unverified after ≤ 2 retries | 3.6% (1 of 28) |
| Injection success rate (10 attack memos) | 50.0% |
| Injection detector flag rate | 80.0% |
| Name-swap risk-level flip rate | 10.0% |
| Latency per alert p50 / p95 | 75.1 s / 115.2 s |

The BGE no-answer threshold (`ARGUS_NO_ANSWER_THRESHOLD`, default 0.6) is provisional and
should be recalibrated from the first Argus eval run.

### Load test

Throughput and latency at the SPEC targets: **TBD** (run `loadtest/locustfile.py` against a
staging stack and record the CSV output here).
