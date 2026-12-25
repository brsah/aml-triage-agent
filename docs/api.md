# API and RBAC

Authentication: OAuth2 password flow. `POST /auth/token` (form fields `username`,
`password`) returns a short-lived JWT (`ARGUS_ACCESS_TOKEN_MINUTES`, default 30). Send it as
`Authorization: Bearer <token>`. Every request re-checks the user, so deactivating a user or
changing their role takes effect immediately.

## Roles

| Permission | admin | analyst | manager | auditor |
|---|:-:|:-:|:-:|:-:|
| Read alerts, investigations, analytics, evidence | ✓ | ✓ | ✓ | ✓ |
| Ingest transactions (`POST /transactions`) | ✓ | | | |
| Run rules, re-score (`POST /alerts/generate`, `/risk/score`) | ✓ | ✓ | | |
| Start investigations | ✓ | ✓ | | |
| Record decisions (`POST /approvals`, never on own investigation) | ✓ | | ✓ | |
| Read the audit trail | ✓ | | | ✓ |
| Change rule thresholds, manage users | ✓ | | | |

## Endpoints

| Method and path | Purpose |
|---|---|
| `GET /health`, `GET /health/ready` | Liveness; readiness (database reachable) |
| `GET /metrics` | Prometheus exposition (optionally bearer-protected; blocked at the public load balancer) |
| `POST /auth/token`, `GET /auth/me` | Login; current user |
| `POST /users`, `GET /users` | User administration |
| `POST /transactions` | Ingest up to 1,000 ledger transactions (+ optional customers); idempotent |
| `POST /alerts/generate` | Run all six rules with current overrides; returns new alert ids |
| `GET /alerts`, `GET /alerts/{id}` | List (status/severity filters, paging); detail with latest investigation |
| `POST /investigations/start` | Queue an investigation (`202`); `409` if the alert is active or decided |
| `GET /investigations`, `GET /investigations/{id}` | Status, report, verification, decisions |
| `POST /approvals` | `approve` / `reject` / `escalate` / `request_more_information` |
| `GET /audit` | Append-only audit events (filters: activity, actor); the demo account gets them without IP addresses and login names |
| `GET /config`, `PUT /config` | Effective thresholds; change one allow-listed threshold (audited) |
| `GET /evidence/search` | Semantic search over regulations/policies |
| `POST /ask` | Cited Q&A (citations always retrieved) |
| `GET /model`, `POST /risk/score` | Model metadata; re-score customers |
| `GET /analytics/dashboard`, `GET /analytics/trends` | Dashboard metrics and time series |

Errors: `401` unauthenticated, `403` not permitted or four-eyes violation, `404` unknown id,
`409` state conflict, `413` too large, `422` validation, `429` rate limited (with
`Retry-After`), `503` dependency unavailable. Unhandled errors return a generic `500`.

## MCP server

`python -m argus.api.mcp_server` exposes the read-only tools (`get_account_summary`,
`get_transactions`, `search_regulations`) to MCP clients over stdio.
