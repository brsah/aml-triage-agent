"""Command line: argus db-upgrade | create-user | bootstrap | demo-seed | fetch-docs | generate
| index | alerts | triage | ask | worker | eval."""

from __future__ import annotations

import argparse
import getpass
import json
import runpy
import sys
from pathlib import Path

from argus.config import Settings, get_settings
from argus.domain.models import APPROVAL_STATUS, TriageResult

ACTIONS = list(APPROVAL_STATUS)


def cmd_db_upgrade(s: Settings, _: argparse.Namespace) -> None:
    from alembic import command
    from alembic.config import Config

    from argus.bootstrap import postgres_checkpointer

    command.upgrade(Config("alembic.ini"), "head")
    _, close = postgres_checkpointer(s, setup=True)  # LangGraph checkpoint tables
    close()
    print("database schema at head (including LangGraph checkpoint tables)")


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
        rows = AlertRepository(session).list(status=a.status, limit=a.top)
    for al, status in rows:
        print(
            f"{al.alert_id}  {al.account_id}  {'+'.join(al.rule_ids):<32} {al.severity:<6} "
            f"{status:<18} total={al.total_amount:>12,.2f}  priority={al.priority:>14,.2f}"
        )


def _show(r: TriageResult) -> None:
    flag = "VERIFIED" if r.status == "verified" else "UNVERIFIED - review with extra care"
    print(f"\n=== {r.alert_id} / {r.investigation_id}: {flag} (attempts={r.attempts}) ===")
    if r.report is not None:
        print(json.dumps(r.report.model_dump(mode="json"), indent=2))
    else:
        print("No report. Raw output:\n" + r.raw_output)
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


def _top_open_alert(s: Settings) -> str:
    from argus.bootstrap import session_factory
    from argus.database.repositories import AlertRepository

    with session_factory(s)() as session:
        top = AlertRepository(session).list(status="open", limit=1)
    if not top:
        sys.exit("no open alerts; run `argus generate`")
    return top[0][0].alert_id


def cmd_triage(s: Settings, a: argparse.Namespace) -> None:
    from argus.bootstrap import build_service, session_factory

    user = f"cli:{getpass.getuser()}"
    alert_id = a.alert_id or _top_open_alert(s)
    service, _, close = build_service(s, session_factory(s))
    try:
        _show(service.triage(alert_id, actor=user))
        choices = {*ACTIONS, "skip"}
        action = a.decision
        while action not in choices:
            action = input(f"\nanalyst decision [{'/'.join(sorted(choices))}]: ").strip().lower()
        if action == "skip":
            print("left pending; decide later via the API or dashboard")
            return
        note = a.note if a.note is not None else input("note: ")
        reviewer = a.reviewer or input("reviewer username (four-eyes; not you): ").strip()
        if not reviewer or reviewer == user:
            sys.exit("a different reviewer must record the decision")
        d = service.decide(alert_id, action, note, analyst=reviewer)
        print(f"decision saved: {d.action} ({d.status}, prompt {d.prompt_version})")
    finally:
        close()


def cmd_ask(s: Settings, a: argparse.Namespace) -> None:
    from argus.bootstrap import embedder_from_settings, llm_from_settings, session_factory
    from argus.database.vector_store import PgVectorStore
    from argus.rag.qa import answer_question

    store = PgVectorStore(session_factory(s), embedder_from_settings(s))
    if not store.count():
        sys.exit("document index is empty; run `argus index`")
    ans = answer_question(
        store, llm_from_settings(s), a.question, s.retrieve_k, s.no_answer_threshold
    )
    print(ans.answer)
    for c in ans.citations:
        print(f"  [{c}]")


def cmd_create_user(s: Settings, a: argparse.Namespace) -> None:
    import os

    from argus.auth.security import hash_password
    from argus.bootstrap import session_factory
    from argus.database.platform_stores import SqlAuditSink, SqlUserStore

    password = os.environ.get("ARGUS_NEW_USER_PASSWORD") or getpass.getpass("password: ")
    factory = session_factory(s)
    try:
        user = SqlUserStore(factory).create(a.username, a.role, hash_password(password))
    except ValueError as exc:
        sys.exit(str(exc))
    SqlAuditSink(factory).append(
        f"cli:{getpass.getuser()}",
        "configuration_change",
        {"event": "user_created", "username": user.username, "role": user.role},
    )
    print(f"created {user.role} {user.username}")


def cmd_bootstrap(s: Settings, a: argparse.Namespace) -> None:
    """Idempotent first-run setup: public documents, pgvector index, first admin account."""
    import os

    from argus.application.usecases import ensure_admin
    from argus.auth.security import hash_password
    from argus.bootstrap import session_factory
    from argus.database.platform_stores import SqlAuditSink, SqlUserStore

    cmd_fetch_docs(s, a)
    cmd_index(s, a)
    password = os.environ.get("ARGUS_BOOTSTRAP_ADMIN_PASSWORD", "")
    if not password:
        print("ARGUS_BOOTSTRAP_ADMIN_PASSWORD not set: no admin account created")
        return
    if len(password) < 12:
        sys.exit("ARGUS_BOOTSTRAP_ADMIN_PASSWORD must be at least 12 characters")
    username = os.environ.get("ARGUS_BOOTSTRAP_ADMIN_USERNAME", "admin")
    factory = session_factory(s)
    created = ensure_admin(
        SqlUserStore(factory),
        SqlAuditSink(factory),
        username,
        hash_password(password),
        "cli:bootstrap",
    )
    print(f"created admin {username}" if created else "users already exist: admin unchanged")


def cmd_demo_seed(s: Settings, a: argparse.Namespace) -> None:
    """Idempotent public-demo data: synthetic alerts and risk scores, a few investigations left
    awaiting approval, and a read-only demo account. Decisions are never recorded here: the
    human approval step stays human."""
    import os

    from argus.application.usecases import demo_alerts_to_investigate, ensure_demo_user
    from argus.auth.security import hash_password
    from argus.bootstrap import build_service, load_scorer, session_factory
    from argus.database.platform_stores import SqlAuditSink, SqlUserStore
    from argus.database.repositories import AlertRepository

    factory = session_factory(s)

    def all_alerts() -> list[tuple[str, str]]:
        with factory() as session:
            return [(al.alert_id, st) for al, st in AlertRepository(session).list(limit=100_000)]

    alerts = all_alerts()
    if not alerts:
        cmd_generate(s, a)
        if load_scorer(s) is not None:
            cmd_score(s, a)
        alerts = all_alerts()
    open_ids = [alert_id for alert_id, status in alerts if status == "open"]
    todo = demo_alerts_to_investigate(open_ids, len(alerts) - len(open_ids), a.investigations)
    if todo:
        service, _, close = build_service(s, factory)
        try:
            for alert_id in todo:
                result = service.triage(alert_id, actor="cli:demo-seed")
                print(f"investigated {alert_id}: {result.status}, awaiting approval")
        finally:
            close()
    else:
        print("demo investigations already present")

    password = os.environ.get("ARGUS_DEMO_PASSWORD", "")
    if not password:
        print("ARGUS_DEMO_PASSWORD not set: no demo account created")
        return
    if len(password) < 12:
        sys.exit("ARGUS_DEMO_PASSWORD must be at least 12 characters")
    username = os.environ.get("ARGUS_DEMO_USERNAME", "demo")
    created = ensure_demo_user(
        SqlUserStore(factory),
        SqlAuditSink(factory),
        username,
        hash_password(password),
        "cli:demo-seed",
    )
    print(f"created read-only demo user {username}" if created else f"user {username} exists")


def cmd_score(s: Settings, _: argparse.Namespace) -> None:
    from argus.application.usecases import score_customers
    from argus.bootstrap import load_scorer, load_shadow_scorer, session_factory
    from argus.database.platform_stores import SqlAuditSink, SqlLedgerStore

    scorer = load_scorer(s)
    if scorer is None:
        sys.exit(f"no model in {s.model_dir}; run `make train`")
    factory = session_factory(s)
    scores = score_customers(
        SqlLedgerStore(factory),
        scorer,
        SqlAuditSink(factory),
        s,
        f"cli:{getpass.getuser()}",
        load_shadow_scorer(s),
    )
    print(f"scored {len(scores)} customers with model {scorer.meta.version}")


def cmd_shadow_report(s: Settings, a: argparse.Namespace) -> None:
    """Compare the live and candidate models on current data; writes nothing to the database."""
    from argus.application.usecases import shadow_comparison
    from argus.bootstrap import load_scorer, session_factory
    from argus.database.platform_stores import SqlLedgerStore
    from argus.ml.shadow import compare, load_shadow

    live = load_scorer(s)
    shadow = load_shadow(a.model or s.shadow_model_dir or s.model_dir / "shadow")
    if live is None or shadow is None:
        sys.exit("live or candidate model missing; run `make train` / `make train-shadow`")
    table = shadow_comparison(SqlLedgerStore(session_factory(s)), live, shadow, s)
    print(f"live {live.meta.version} vs candidate {shadow.meta.version}")
    for name, value in compare(table["live"], table["shadow"]).items():
        print(f"  {name}: {value:g}")
    print("largest disagreements:")
    print(table.head(a.top).to_string())
    if a.out:
        table.to_csv(a.out)
        print(f"wrote {len(table)} customers to {a.out}")


def cmd_worker(s: Settings, _: argparse.Namespace) -> None:
    from argus.worker import run_worker

    run_worker(s)


def cmd_eval(_: Settings, __: argparse.Namespace) -> None:
    sys.path.insert(0, str(Path.cwd()))
    runpy.run_module("eval.run_eval", run_name="__main__")


def build_parser() -> argparse.ArgumentParser:
    """All sub-commands."""
    p = argparse.ArgumentParser(prog="argus", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("db-upgrade", help="apply migrations (and LangGraph checkpoint tables)")
    sub.add_parser("fetch-docs", help="download public FinCEN PDFs")
    g = sub.add_parser("generate", help="synthetic data -> database, then rule alerts")
    g.add_argument("--accounts", type=int, default=500)
    g.add_argument("--days", type=int, default=60)
    g.add_argument("--seed", type=int, default=42)
    sub.add_parser("index", help="chunk + embed regulations and policies into pgvector")
    al = sub.add_parser("alerts", help="list alerts by priority")
    al.add_argument("--top", type=int, default=50)
    al.add_argument("--status", default=None)
    t = sub.add_parser("triage", help="investigate one alert, then record a human decision")
    t.add_argument("alert_id", nargs="?", help="default: highest-priority open alert")
    t.add_argument("--top", action="store_true", help="investigate the top open alert")
    t.add_argument("--decision", choices=[*ACTIONS, "skip"])
    t.add_argument("--note")
    t.add_argument("--reviewer", help="username recording the decision (not the starter)")
    q = sub.add_parser("ask", help="cited Q&A over regulations and policies")
    q.add_argument("question")
    sub.add_parser("eval", help="run the real-LLM evaluation -> eval/report.md")
    u = sub.add_parser("create-user", help="create a platform user (password from prompt/env)")
    u.add_argument("username")
    u.add_argument("--role", required=True, choices=["admin", "analyst", "manager", "auditor"])
    sub.add_parser("worker", help="consume the RabbitMQ investigation queue")
    sub.add_parser("score", help="score every customer with the trained risk model")
    sr = sub.add_parser("shadow-report", help="compare live and candidate risk models (read-only)")
    sr.add_argument("--model", type=Path, help="candidate directory (default: models/shadow)")
    sr.add_argument("--top", type=int, default=10, help="disagreements to print")
    sr.add_argument("--out", type=Path, help="also write every customer to this CSV file")
    sub.add_parser(
        "bootstrap", help="first-run setup: fetch + index documents, create the first admin"
    )
    d = sub.add_parser(
        "demo-seed", help="public demo: synthetic data, a few investigations, read-only login"
    )
    d.add_argument("--investigations", type=int, default=3, help="paused investigations to keep")
    d.add_argument("--accounts", type=int, default=500)
    d.add_argument("--days", type=int, default=60)
    d.add_argument("--seed", type=int, default=42)
    return p


HANDLERS = {
    "db-upgrade": cmd_db_upgrade,
    "fetch-docs": cmd_fetch_docs,
    "generate": cmd_generate,
    "index": cmd_index,
    "alerts": cmd_alerts,
    "triage": cmd_triage,
    "ask": cmd_ask,
    "eval": cmd_eval,
    "create-user": cmd_create_user,
    "worker": cmd_worker,
    "score": cmd_score,
    "bootstrap": cmd_bootstrap,
    "demo-seed": cmd_demo_seed,
}


def main(argv: list[str] | None = None) -> None:
    """Entry point for the ``argus`` command."""
    args = build_parser().parse_args(argv)
    HANDLERS[args.cmd](get_settings(), args)


if __name__ == "__main__":
    main()
