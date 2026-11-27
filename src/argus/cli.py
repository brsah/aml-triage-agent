"""Command line: argus db-upgrade | fetch-docs | generate | index | alerts | triage | ask | eval."""

from __future__ import annotations

import argparse
import json
import runpy
import sys
from pathlib import Path

from argus.config import Settings, get_settings
from argus.domain.models import TriageResult


def cmd_db_upgrade(_: Settings, __: argparse.Namespace) -> None:
    from alembic import command
    from alembic.config import Config

    command.upgrade(Config("alembic.ini"), "head")
    print("database schema at head")


def cmd_fetch_docs(s: Settings, _: argparse.Namespace) -> None:
    from argus.rag.documents import fetch_documents

    fetched = fetch_documents(s.regulations_dir)
    print(f"fetched {len(fetched)} new document(s) into {s.regulations_dir}: {fetched}")


def cmd_generate(s: Settings, a: argparse.Namespace) -> None:
    from argus.bootstrap import ingest_frames, run_rules, session_factory
    from argus.infrastructure.synthetic import generate, save_labels

    data = generate(n_accounts=a.accounts, days=a.days, seed=a.seed)
    save_labels(data, s.generated_dir)  # eval/ml only; labels never enter the database
    factory = session_factory(s)
    n_acc, n_tx = ingest_frames(factory, data.transactions, data.accounts)
    new_alerts = run_rules(s, factory)
    print(
        f"ingested {n_tx} transactions, {n_acc} accounts; {len(new_alerts)} new alerts "
        f"(labels -> {s.generated_dir})"
    )


def cmd_index(s: Settings, _: argparse.Namespace) -> None:
    from argus.bootstrap import embedder_from_settings, index_documents, session_factory
    from argus.database.vector_store import PgVectorStore

    store = PgVectorStore(session_factory(s), embedder_from_settings(s))
    n_chunks, n_docs = index_documents(s, store)
    if not n_chunks:
        sys.exit(f"no documents in {s.regulations_dir} or {s.policies_dir}")
    print(f"indexed {n_chunks} chunks from {n_docs} docs into pgvector")


def cmd_alerts(s: Settings, a: argparse.Namespace) -> None:
    from argus.bootstrap import session_factory
    from argus.database.repositories import AlertRepository

    with session_factory(s)() as session:
        rows = AlertRepository(session).list(limit=a.top)
    for al, status in rows:
        print(
            f"{al.alert_id}  {al.account_id}  {'+'.join(al.rule_ids):<32} {al.severity:<6} "
            f"{status:<10} total={al.total_amount:>12,.2f}  priority={al.priority:>14,.2f}"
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
    from argus.bootstrap import load_runtime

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
    from argus.bootstrap import embedder_from_settings, ollama_from_settings, session_factory
    from argus.database.vector_store import PgVectorStore
    from argus.rag.qa import answer_question

    store = PgVectorStore(session_factory(s), embedder_from_settings(s))
    if not store.count():
        sys.exit("document index is empty; run `argus index`")
    ans = answer_question(
        store, ollama_from_settings(s), a.question, s.retrieve_k, s.no_answer_threshold
    )
    print(ans.answer)
    for c in ans.citations:
        print(f"  [{c}]")


def cmd_eval(_: Settings, __: argparse.Namespace) -> None:
    sys.path.insert(0, str(Path.cwd()))
    runpy.run_module("eval.run_eval", run_name="__main__")


def main(argv: list[str] | None = None) -> None:
    """Entry point for the ``argus`` command."""
    p = argparse.ArgumentParser(prog="argus", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("db-upgrade", help="apply Alembic migrations to the configured database")
    sub.add_parser("fetch-docs", help="download public FinCEN PDFs")
    g = sub.add_parser("generate", help="synthetic data -> database, then rule alerts")
    g.add_argument("--accounts", type=int, default=500)
    g.add_argument("--days", type=int, default=60)
    g.add_argument("--seed", type=int, default=42)
    sub.add_parser("index", help="chunk + embed regulations and policies into pgvector")
    al = sub.add_parser("alerts", help="list alerts by priority")
    al.add_argument("--top", type=int, default=50)
    t = sub.add_parser("triage", help="run the agent on one alert, then approve/reject")
    t.add_argument("alert_id", nargs="?", help="default: highest-priority alert")
    t.add_argument("--top", action="store_true", help="triage the highest-priority alert")
    t.add_argument("--decision", choices=["approve", "reject", "skip"])
    t.add_argument("--note")
    q = sub.add_parser("ask", help="cited Q&A over regulations and policies")
    q.add_argument("question")
    sub.add_parser("eval", help="run the real-LLM evaluation -> eval/report.md")
    args = p.parse_args(argv)
    handlers = {
        "db-upgrade": cmd_db_upgrade,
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
