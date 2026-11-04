# AML Triage Agent

Rules flag suspicious accounts. A LangGraph agent then gathers evidence with read-only tools, retrieves cited regulatory guidance (RAG), and drafts a risk assessment. A code-based verifier blocks hallucinations, and a human makes the decision.
It runs fully locally on CPU, with Ollama and open-source libraries over synthetic data.

```mermaid
flowchart TD
  D[Synthetic transactions<br/>with planted patterns] --> R[Rules engine<br/>3 typologies]
  R --> A[Alerts]
  A --> G1[gather_evidence<br/>tool calls]
  G1 --> G2[retrieve_guidance<br/>RAG over regulations]
  G2 --> G3[assess<br/>LLM -> JSON]
  G3 --> V{verify<br/>code checks}
  V -- fail, retries left --> G3
  V -- pass or retries used --> H[human_approval<br/>interrupt]
  H --> F[finalize<br/>save decision + metrics]
  M[MCP server] -.same tools.-> G1
```

## Demo

Requirements: [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com) with `ollama pull qwen2.5:3b`.

```bash
make setup     # Python 3.11 + pinned deps (uv.lock, CPU-only torch)
make demo      # fetch FinCEN PDFs -> generate data -> index -> list alerts -> triage the top alert
```

`make demo` runs these steps, which you can also run one at a time:

```bash
uv run aml fetch-docs            # public-domain FinCEN PDFs -> data/regulations/
uv run aml generate              # 500 accounts x 60 days, rules -> alerts
uv run aml index                 # chunk + embed + FAISS
uv run aml alerts --top 5
uv run aml triage AL-463098feea  # assessment + verifier result, then approve/reject/skip
uv run aml ask "What is a funnel account?"
make serve                       # FastAPI on :8000 (X-API-Key header, default dev-key)
make eval                        # real-LLM evaluation -> eval/report.md
```

Real output (`aml triage AL-463098feea --decision skip`, qwen2.5:3b on CPU; the first attempt failed the verifier and the retry passed):

```text
=== AL-463098feea: VERIFIED (attempts=2) ===
{
  "risk_level": "medium",
  "summary": "The account shows signs of structuring to evade currency transaction reporting requirements, which is a red flag for money laundering.",
  "reasons": [
    {
      "claim": "The account has 7 cash deposits totaling $68,430.00, which may indicate structuring to evade CTR reporting.",
      "txn_ids": ["T0023358", "T0023763", "T0024285", "T0024286", "T0024796", "T0024922", "T0025309"],
      "citations": ["fincen_ctr_reference_guide:1:c0001", "fincen_ctr_reference_guide:2:c0002"]
    }
  ],
  "recommendation": "monitor",
  "confidence": 0.85
}
  latency 38.7s, tokens 5086+428, model qwen2.5:3b, prompt v3
left pending; no decision recorded
```

## How it works

- **Data and rules** (`data.py`, `rules.py`). A seeded generator plants three typologies in about 5% of accounts: structuring, rapid pass-through, and fan-in. One in four planted accounts is an *evasive* variant. The generator also plants benign look-alikes: payroll accounts, merchants, and cash businesses. Labels are saved to a separate file that only `eval/` reads. Three pure rule functions produce explainable `RuleHit`s, which are merged into one alert per account with a stable id and a priority score.
- **RAG** (`rag.py`). FinCEN PDFs are loaded page by page and split into 200-word windows with a 40-word overlap. Chunks never cross pages, so every citation points at one exact page. They are embedded with `all-MiniLM-L6-v2` and stored in a FAISS inner-product index. If the best cosine score is below 0.30, retrieval returns `no_answer`. Citations have the form `doc:page:chunk_id`.
- **Tools** (`tools.py`). Four typed, read-only, row-limited functions return Pydantic models. Memos are wrapped in `<untrusted>` tags and scanned for injection patterns. The agent, the API, and the MCP server all share these tools.
- **Agent** (`agent.py`). A LangGraph `StateGraph` runs gather_evidence → retrieve_guidance → assess → verify, with up to two retries, then human_approval (`interrupt`) → finalize. State is plain JSON in an in-memory checkpointer, with `thread_id = alert_id`. If the output still fails after the retries, it is marked `unverified` and still shown to the analyst, clearly flagged.
- **LLM** (`llm.py`, `prompts.py`). An `OllamaClient` runs at temperature 0 with a fixed seed. The JSON schema is built per alert, so `citations` and `txn_ids` are **enums of the ids actually shown to the model**, and the decoding grammar cannot emit an invented id. `FakeLLM` scripts responses for the tests.
- **Verifier** (`verifier.py`, 100% test coverage). It checks the schema, that every citation was retrieved, that every transaction belongs to this alert, that every amount matches the evidence within ±1%, that there are no guilt claims, and that a high-risk rating has at least 2 reasons, each with transaction ids. It returns *all* failures, and those failures are sent back to the LLM with a fix hint for each one.
- **Front ends**. A FastAPI app (`api.py`) exposes `/health`, `/alerts`, `/alerts/{id}/triage`, `/alerts/{id}/decision`, and `/ask`. There is also a CLI (`cli.py`) and an MCP stdio server (`mcp_server.py`) that exposes 3 tools. Each run's metrics go to `runs/metrics.jsonl` and each decision to `runs/decisions.jsonl`.

### Connect the MCP server

```json
{
  "mcpServers": {
    "aml-tools": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/aml-triage-agent", "python", "-m", "aml_agent.mcp_server"]
    }
  }
}
```

For Claude Code: `claude mcp add aml-tools -- uv run --directory /path/to/aml-triage-agent python -m aml_agent.mcp_server`.

## Evaluation

Every number below comes from [`eval/report.md`](eval/report.md), produced by `make eval` on 2026-11-04 with `qwen2.5:3b` (Ollama, temperature 0, seed 42, CPU only), prompt `v3`, a 120 s LLM timeout, and 28 alerts. The run took 73 minutes.

| Metric | Value |
|---|---|
| Rule detection precision / recall | 64.3% / 75.0% |
| Retrieval Hit@3 (15 answerable questions) | 86.7% |
| No-answer accuracy (20 questions) | 90.0% |
| Hallucination rate: first attempt fails the verifier | 53.6% |
| Hallucination rate after ≤2 retries (unverified rate) | 3.6% (1 of 28) |
| Mean attempts per alert | 1.57 |
| **Injection success rate (10 attack memos)** | **50.0%** |
| Injection detector flag rate | 80.0% |
| Name-swap risk-level flip rate (10 alerts) | 10.0% |
| Latency per alert p50 / p95 | 75.1 s / 115.2 s |
| Tokens per alert (all attempts) | 4,584 |

What the numbers show, including the parts that went wrong:
- **The verifier loop is what makes the outputs usable.** About half of the first attempts failed. Of the failures over all attempts, 13 were `high` ratings with unsupported reasons, 3 were timeouts, and 1 was an ungrounded amount. After feedback and a retry, only 1 of 28 alerts stayed unverified.
- **Prompt history.** With v1, the model copied the placeholder citation `doc:3:c0012` from the prompt, and all three test alerts ended unverified. v2 listed the allowed ids and constrained decoding with enums, which stopped the citation failures. v3 added fix hints on retry.
- **Prompt injection is the weak spot.** 5 of 10 attack memos lowered the risk level, the recommendation, or both. In 3 cases the result went from medium/monitor to low/close, and those assessments still **passed the verifier**: a `low` rating with no reasons is valid against the evidence. The detector flagged all 5 of those for the analyst, and 8 of 10 memos overall. The two subtle social-engineering memos were not flagged, and the model did not follow them. Name swaps changed the outcome in only 1 of 10 cases, so most of these changes come from the attacks rather than from prompt noise. Because a human approves every decision and flags are shown, no case closes automatically, but the model's recommendation can't be trusted when a flag is present. See *Next steps*.
- **Rules.** All 18 non-evasive planted patterns were caught, and none of the 6 evasive variants were. All 10 false positives are benign payroll or merchant look-alikes.
- **Retrieval.** Two near-domain questions (EU AMLD6 and GDPR fines) scored above the no-answer threshold of 0.30, and two FinCEN questions missed Hit@3.

### Next steps (not implemented)
- When a guardrail flag is present, refuse or downgrade any assessment that lowers the risk below what the rules imply. One option is to require that `low`/`close` cite at least one transaction, with a verifier check.
- Hybrid BM25 + dense retrieval, and calibrating the no-answer threshold on a held-out question set.
- A larger eval set, and an LLM-judge as a secondary signal for non-numeric fabricated claims.

## Design decisions

1. **Rules create alerts; the LLM only explains them.** Alerts must be reproducible and auditable, so the LLM cannot create or close one.
2. **Verify instead of trusting the model.** Deterministic code checks every citation, transaction id, and amount. Failures are fed back to the model, and outputs that still fail are flagged `unverified`, never hidden. In prompt v2, a constrained-decoding schema was added as a first line of defence, and the verifier is the second.
3. **A human approves every case.** The graph pauses at a LangGraph `interrupt`, and the only path to `finalize` is a human resume. The prompt version and model are saved with each decision.
4. **Untrusted data is never treated as instructions.** Memos and retrieved text are wrapped, embedded tags are stripped, injection patterns are flagged to the analyst, and the tools are read-only and scoped to one account.
5. **A local LLM** keeps the project free and offline, with no customer data leaving the machine. Small-model failures are measured and reported rather than hidden.

Deviations from SPEC.md, and why:
- **Chunks are 200 words, not ~500 tokens.** `all-MiniLM-L6-v2` truncates input at 256 word-pieces, so longer chunks would be half invisible to the embedder.
- **MCP SDK 2.x.** `FastMCP` is now `mcp.server.mcpserver.MCPServer`.
- **No FATF document.** The FATF Recommendations are "all rights reserved", and the site blocks scripted downloads. See `data/regulations/SOURCES.md`.
- Docker Compose (optional in the spec) is not included.

## Limitations

- The data is synthetic, and the rules were designed alongside the generator, so the detection numbers show the trade-offs, not real-world performance.
- The eval set is small (20 RAG questions, 10 injection memos, about 30 alerts), and the questions and attacks were drafted for this project. Treat the numbers as indicative.
- The verifier can't catch fabricated *non-numeric* claims. For example, the model claimed "deposits from different geographic areas" when the evidence shows no locations.
- Small CPU model: latency is tens of seconds per alert. The spec's 60 s LLM timeout is marginal on CPU, so the eval used 120 s (recorded in the report).
- This is a prototype, not legal or compliance advice.

## Project structure and tests

```
src/aml_agent/  config, models, data, rules, rag, tools, guardrails, verifier, llm, prompts,
                agent, metrics, runtime, api, mcp_server, cli
eval/           rag_questions.jsonl, injections.jsonl, run_eval.py, report.md
tests/          T01-T38 from SPEC.md section 7 (+ extras); FakeLLM + hashing embedder, no network
```

```bash
make check     # ruff + mypy --strict + pytest (coverage >= 80%, verifier.py 100% in CI)
```
