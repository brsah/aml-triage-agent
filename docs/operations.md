# Operations

## Metrics (Prometheus, `GET /metrics`; workers on `:9100/metrics`)

| SPEC name | Exported metric |
|---|---|
| `alert_generation_latency` | `alert_generation_latency_seconds` (histogram) |
| `investigation_latency` | `investigation_latency_seconds{status}` |
| `llm_latency` | `llm_latency_seconds{model}` |
| `token_usage` | `token_usage_total{model,kind}` |
| `approval_time` | `approval_time_seconds{decision}` (pause -> human decision) |
| `api_requests_total` | `api_requests_total{method,route,status}` (route templates, not raw paths) |

Also: `api_request_duration_seconds`, `alerts_created_total{rule}`,
`investigations_in_progress`, `investigation_failures_total`, `verifier_failures_total{code}`,
`rate_limited_requests_total{scope}`, `logins_total{outcome}`.

The Grafana dashboard `docker/grafana/dashboards/argus-overview.json` and the alert rules in
`docker/prometheus/alerts.yml` (5xx rate, crashing investigations, slow investigations,
unverified-rate regression, approval backlog, login bursts) are provisioned by Compose and
can be imported into managed Grafana / Prometheus.

## Tracing

Set `ARGUS_OTEL_ENDPOINT` to an OTLP/HTTP collector. Spans cover HTTP requests, SQL statements
(text stripped by the bundled collector config), each graph node, and the worker, with trace
context propagated through RabbitMQ messages.

## Logs

JSON lines on stdout with `timestamp`, `level`, `logger`, `message`, `service`, `trace_id`,
`span_id`, and extra fields. Ship them with the platform's log driver (CloudWatch, Log
Analytics, OCI Logging).

## Runbook

| Symptom | First checks |
|---|---|
| `ArgusInvestigationsFailing` | Worker logs/traces for the investigation id; the investigation is `failed` and its alert reopened; check LLM credentials and timeout (`ARGUS_LLM_TIMEOUT_S`) |
| Queue backlog grows | Worker count vs. max; LLM latency panel; dead-letter queue `argus.investigations.dlq` |
| `ArgusUnverifiedRateHigh` | Verifier failures by code; recent prompt or model change; run `make eval` |
| `429` storms | Client IPs in logs; raise `ARGUS_RATE_LIMIT_PER_MINUTE` only for known integrations |
| Readiness failing | Database reachability and pool exhaustion (`ARGUS_DB_POOL_SIZE`) |

## Backups and recovery

Managed database backups (35 days on AWS/Azure/OCI policies in Terraform) and point-in-time
recovery. Audit logs are append-only in the database; export them to immutable object
storage (S3 Object Lock / immutable blob) to meet retention rules. LangGraph checkpoints live
in the same database, so a restore brings paused investigations back with it.
