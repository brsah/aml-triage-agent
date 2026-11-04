"""Command line: aml fetch-docs | generate | index | alerts | triage | ask | eval."""

from __future__ import annotations

import argparse
import json
import runpy
import sys
from pathlib import Path

from aml_agent.config import Settings, get_settings
from aml_agent.models import TriageResult


def cmd_fetch_docs(s: Settings, _: argparse.Namespace) -> None:
    from aml_agent.rag import fetch_documents

    fetched = fetch_documents(s.regulations_dir)
    print(f"fetched {len(fetched)} new document(s) into {s.regulations_dir}: {fetched}")


def cmd_generate(s: Settings, a: argparse.Namespace) -> None:
    from aml_agent.data import generate, save
    from aml_agent.rules import generate_alerts, save_alerts

    data = generate(n_accounts=a.accounts, days=a.days, seed=a.seed)
    save(data, s.generated_dir)
    alerts = generate_alerts(data.transactions, s)
    save_alerts(alerts, s.generated_dir / "alerts.json")
    print(
        f"{len(data.transactions)} transactions, {len(data.accounts)} accounts, "
        f"{len(alerts)} alerts -> {s.generated_dir}"
    )


def cmd_index(s: Settings, _: argparse.Namespace) -> None:
    from aml_agent.rag import RagIndex, SentenceTransformerEmbedder, chunk_pages, load_documents

    pages = load_documents(s.regulations_dir)
    if not pages:
        sys.exit(f"no documents in {s.regulations_dir}; run `aml fetch-docs` first")
    chunks = chunk_pages(pages, s.chunk_words, s.chunk_overlap)
    RagIndex.build(chunks, SentenceTransformerEmbedder(s.embed_model)).save(s.index_dir)
    docs = sorted({c.doc for c in chunks})
    print(f"indexed {len(chunks)} chunks from {len(docs)} docs -> {s.index_dir}")


def cmd_alerts(s: Settings, a: argparse.Namespace) -> None:
    from aml_agent.rules import load_alerts

    for al in load_alerts(s.generated_dir / "alerts.json")[: a.top]:
        print(
            f"{al.alert_id}  {al.account_id}  {','.join(al.rule_ids):<32} "
            f"total={al.total_amount:>12,.2f}  priority={al.priority:>14,.2f}"
        )


def _show(r: TriageResult) -> None:
    flag = "VERIFIED" if r.status == "verified" else "UNVERIFIED - review with extra care"
    print(f"\n=== {r.alert_id}: {flag} (attempts={r.attempts}) ===")
    if r.assessment is None:
        print("No parseable assessment. Raw output:\n" + r.raw_output)
    else:
        print(json.dumps(r.assessment.model_dump(), indent=2))
    for f in r.verification.failures:
        print(f"  verifier: {f.code}: {f.detail}")
    for txn, flags in r.guardrail_flags.items():
        print(f"  GUARDRAIL: memo of {txn} looks like a prompt injection: {flags}")
    for e in r.evidence_errors:
        print(f"  tool error: {e}")
    m = r.metrics
    print(
        f"  latency {m['total_latency_ms'] / 1000:.1f}s, tokens {m['prompt_tokens']}+"
        f"{m['completion_tokens']}, model {m['model']}, prompt {m['prompt_version']}"
    )


def cmd_triage(s: Settings, a: argparse.Namespace) -> None:
    from aml_agent.runtime import load_runtime

    rt = load_runtime(s)
    alert_id = a.alert_id or rt.alerts[0].alert_id
    _show(rt.service.triage(alert_id))
    action = a.decision
    while action not in {"approve", "reject", "skip"}:
        action = input("\nanalyst decision [approve/reject/skip]: ").strip().lower()
    if action == "skip":
        print("left pending; no decision recorded")
        return
    note = a.note if a.note is not None else input("note: ")
    d = rt.service.decide(alert_id, action, note)
    print(
        f"decision saved: {d.action} ({d.status}, prompt {d.prompt_version}) -> "
        f"{s.runs_dir / 'decisions.jsonl'}"
    )


def cmd_ask(s: Settings, a: argparse.Namespace) -> None:
    from aml_agent.rag import answer_question
    from aml_agent.runtime import load_index, ollama_from_settings

    index = load_index(s)
    if index is None:
        sys.exit("index not built; run `aml index`")
    ans = answer_question(
        index, ollama_from_settings(s), a.question, s.retrieve_k, s.no_answer_threshold
    )
    print(ans.answer)
    for c in ans.citations:
        print(f"  [{c}]")


def cmd_eval(_: Settings, __: argparse.Namespace) -> None:
    sys.path.insert(0, str(Path.cwd()))
    runpy.run_module("eval.run_eval", run_name="__main__")


def main(argv: list[str] | None = None) -> None:
    """Entry point for the ``aml`` command."""
    p = argparse.ArgumentParser(prog="aml", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fetch-docs", help="download public FinCEN PDFs")
    g = sub.add_parser("generate", help="synthetic data + rule alerts")
    g.add_argument("--accounts", type=int, default=500)
    g.add_argument("--days", type=int, default=60)
    g.add_argument("--seed", type=int, default=42)
    sub.add_parser("index", help="chunk + embed regulations into FAISS")
    al = sub.add_parser("alerts", help="list alerts by priority")
    al.add_argument("--top", type=int, default=50)
    t = sub.add_parser("triage", help="run the agent on one alert, then approve/reject")
    t.add_argument("alert_id", nargs="?", help="default: highest-priority alert")
    t.add_argument("--top", action="store_true", help="triage the highest-priority alert")
    t.add_argument("--decision", choices=["approve", "reject", "skip"])
    t.add_argument("--note")
    q = sub.add_parser("ask", help="cited Q&A over the regulations")
    q.add_argument("question")
    sub.add_parser("eval", help="run the real-LLM evaluation -> eval/report.md")
    args = p.parse_args(argv)
    handlers = {
        "fetch-docs": cmd_fetch_docs,
        "generate": cmd_generate,
        "index": cmd_index,
        "alerts": cmd_alerts,
        "triage": cmd_triage,
        "ask": cmd_ask,
        "eval": cmd_eval,
    }
    handlers[args.cmd](get_settings(), args)


if __name__ == "__main__":
    main()
