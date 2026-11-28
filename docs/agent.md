# Investigation agent

## The 12 nodes

| # | Node | What it does | LLM? |
|---|---|---|---|
| 1 | `load_alert` | Validates the alert; refuses one without rule hits (only rules create alerts) | no |
| 2 | `gather_customer_history` | Account summary + KYC profile (occupation, country, opening date, ML score) | no |
| 3 | `retrieve_related_transactions` | 90-day transactions (memos wrapped as untrusted, injection-scanned) + top counterparties | no |
| 4 | `search_regulations` | pgvector search over public regulations, one query per triggered rule | no |
| 5 | `search_policies` | pgvector search over internal policies | no |
| 6 | `gather_evidence` | Assembles the evidence bundle and the citable sources | no |
| 7 | `risk_assessment` | Deterministic 0-100 score: rules, severity, amount vs. threshold, high-risk countries, injection flags, ML score | no |
| 8 | `llm_reasoning` | Asks for a JSON assessment; citation and transaction ids are enums of what was shown | **yes** |
| 9 | `verify` | Deterministic hallucination checks (below); retries `llm_reasoning` up to 2 times | no |
| 10 | `recommendation` | Builds the explainable report from verified parts only | no |
| 11 | `human_approval` | LangGraph `interrupt`; nothing proceeds without a human | no |
| 12 | `final_decision` | Records the human action with model, prompt version, and guardrail flags | no |

Each node is a method on `InvestigationNodes` taking and returning plain dicts, so tests call
any node on its own (`tests/test_workflow.py::test_t54_each_node_runs_independently`).

## Explainable output

Every report has the six SPEC fields: **summary**, **risk assessment** (deterministic score,
level, and every contributing factor), **supporting evidence** (claims with transaction ids
and sources), **regulation citations** (with page and excerpt, only sources that were
retrieved), **confidence score**, and **recommendation** (`close` / `monitor` / `escalate`).

## Verifier (`argus/domain/verifier.py`, 100% test coverage)

| Failure code | Check |
|---|---|
| `schema_invalid` | Output parses as the `Assessment` schema |
| `citation_missing` | Every citation id was retrieved for this investigation |
| `txn_unknown` | Every transaction id belongs to this alert's evidence |
| `number_ungrounded` | Every money amount matches the evidence or a retrieved passage within ±1% |
| `guilt_claim` | No assertion of guilt ("is a money launderer", "committed fraud", ...) |
| `claim_unsupported` | Every claim links to evidence; medium/high risk needs at least one claim |
| `high_risk_unsupported` | High risk needs ≥ 2 claims, each with transaction ids |
| `llm_error` | Timeouts and backend errors are recorded failures, not crashes |

All failures are returned together and sent back to the model with a fix hint per code.

## Human decisions

`approve` (accept the agent's recommendation), `reject`, `escalate` (refer for SAR
consideration), `request_more_information` (the alert can be investigated again). The
person who started an investigation cannot decide it (four-eyes rule, enforced in the API
and mirrored in the dashboard).

## Known limitation (measured in v1)

Prompt injection through memos changed the model's risk level in 5 of 10 attack memos in the
v1 evaluation (see [Testing and evaluation](testing.md)). Mitigations in place: memos are
wrapped as untrusted, flags are shown to the reviewer, the deterministic risk score is
computed independently of the LLM and shown side by side, and no case is ever closed without
a human. A planned control is a verifier rule that rejects an assessment rating risk below
the deterministic level when an injection flag is present.
