import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import type { ApprovalAction, Investigation } from "../api";
import { useAuth } from "../auth";
import { ErrorBox, Loading, SeverityBadge, StatusBadge, fmtDate, fmtPct } from "../components/ui";

// Mirrors argus.domain.models.APPROVAL_STATUS.
const DECISION_STATUS: Record<ApprovalAction, string> = {
  approve: "approved",
  reject: "rejected",
  escalate: "escalated",
  request_more_information: "pending_information",
};

const ACTIONS: { value: ApprovalAction; label: string }[] = [
  { value: "approve", label: "Approve recommendation" },
  { value: "reject", label: "Reject recommendation" },
  { value: "escalate", label: "Escalate (SAR consideration)" },
  { value: "request_more_information", label: "Request more information" },
];

function DecisionForm({ inv }: { inv: Investigation }) {
  const { api, can, session } = useAuth();
  const qc = useQueryClient();
  const [action, setAction] = useState<ApprovalAction>("approve");
  const [note, setNote] = useState("");
  const decide = useMutation({
    mutationFn: () => api.approve(inv.investigation_id, action, note),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["investigation", inv.investigation_id] });
      qc.invalidateQueries({ queryKey: ["investigations"] });
      qc.invalidateQueries({ queryKey: ["alerts"] });
    },
  });
  if (inv.status !== "awaiting_approval") return null;
  if (!can("approvals:write")) return <p className="muted">Awaiting a manager's decision.</p>;
  if (inv.started_by === session?.username)
    return <p className="muted">You started this investigation; another reviewer must decide (four-eyes rule).</p>;
  return (
    <form
      className="card stack"
      aria-label="Decision"
      onSubmit={(e) => {
        e.preventDefault();
        decide.mutate();
      }}
    >
      <h2>Your decision</h2>
      <fieldset style={{ border: "none", padding: 0 }}>
        {ACTIONS.map((a) => (
          <label key={a.value} style={{ display: "block" }}>
            <input type="radio" name="action" value={a.value} checked={action === a.value} onChange={() => setAction(a.value)} /> {a.label}
          </label>
        ))}
      </fieldset>
      <label>
        Note (kept in the audit trail)
        <textarea value={note} onChange={(e) => setNote(e.target.value)} maxLength={4000} rows={3} style={{ width: "100%" }} />
      </label>
      {decide.isError && <ErrorBox error={decide.error} />}
      <button className="primary" type="submit" disabled={decide.isPending}>
        Record decision
      </button>
    </form>
  );
}

export function InvestigationDetailPage() {
  const { id = "" } = useParams();
  const { api } = useAuth();
  const q = useQuery({
    queryKey: ["investigation", id],
    queryFn: () => api.investigation(id),
    refetchInterval: (query) => (query.state.data?.status === "running" ? 3_000 : false),
  });
  if (q.isPending) return <Loading />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const inv = q.data;
  const result = inv.result;
  const report = result?.report;

  return (
    <div className="stack">
      <div className="row">
        <h1 style={{ margin: 0 }}>Investigation {inv.investigation_id}</h1>
        <StatusBadge status={inv.status} />
        {result && <StatusBadge status={result.status} />}
      </div>
      <p className="muted">
        Alert <code>{inv.alert_id}</code> · started by {inv.started_by} on {fmtDate(inv.created_at)} ·{" "}
        <Link to="/investigations">all investigations</Link>
      </p>
      {inv.status === "running" && <p>The agent is gathering evidence… this page refreshes automatically.</p>}
      {inv.status === "failed" && <p className="error">The investigation failed; the alert was reopened. See the audit log.</p>}

      {report && (
        <>
          {result?.status === "unverified" && (
            <p role="alert" className="error">
              Unverified: the model's output failed the hallucination checks after all retries. Review the evidence directly.
            </p>
          )}
          <section className="card stack" aria-label="Recommendation">
            <h2>Summary</h2>
            <p>{report.summary}</p>
            <div className="row">
              <span>
                Recommendation: <strong>{report.recommendation ?? "none"}</strong>
              </span>
              <span>Confidence: {fmtPct(report.confidence_score)}</span>
              <span>
                Deterministic risk: <SeverityBadge severity={report.risk_assessment.level} /> {report.risk_assessment.score}/100
              </span>
              {report.llm_risk_level && (
                <span>
                  LLM risk: <SeverityBadge severity={report.llm_risk_level} />
                </span>
              )}
            </div>
          </section>
          <section className="card" aria-label="Risk factors">
            <h2>Risk factors (computed in code)</h2>
            <table>
              <tbody>
                {report.risk_assessment.factors.map((f) => (
                  <tr key={f.name}>
                    <td>{f.detail}</td>
                    <td className="num">+{f.points}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
          <section className="card" aria-label="Supporting evidence">
            <h2>Supporting evidence</h2>
            <table>
              <thead>
                <tr>
                  <th>Claim</th>
                  <th>Transactions</th>
                  <th>Sources</th>
                </tr>
              </thead>
              <tbody>
                {report.supporting_evidence.map((e, i) => (
                  <tr key={i}>
                    <td>{e.claim}</td>
                    <td>{e.txn_ids.join(", ") || "–"}</td>
                    <td>{e.citations.join(", ") || "–"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
          <section className="card stack" aria-label="Citations">
            <h2>Regulation and policy citations</h2>
            {report.regulation_citations.length === 0 && <p className="muted">No sources cited.</p>}
            {report.regulation_citations.map((c) => (
              <div key={c.citation}>
                <strong>{c.doc}</strong> p.{c.page} <span className="badge">{c.doc_type}</span> <code>{c.citation}</code>
                <pre className="excerpt">{c.excerpt}</pre>
              </div>
            ))}
          </section>
        </>
      )}

      {result && (
        <section className="card stack" aria-label="Verification">
          <h2>Verification and guardrails</h2>
          <p>
            Attempts: {result.attempts}. {result.verification.passed ? "All checks passed." : "Failures:"}
          </p>
          {result.verification.failures.length > 0 && (
            <ul>
              {result.verification.failures.map((f, i) => (
                <li key={i}>
                  <code>{f.code}</code>: {f.detail}
                </li>
              ))}
            </ul>
          )}
          {Object.entries(result.guardrail_flags).map(([txn, flags]) => (
            <p key={txn} className="error">
              Memo of {txn} looks like a prompt injection ({flags.join(", ")}); it was treated as data.
            </p>
          ))}
          {result.evidence_errors.map((e) => (
            <p key={e} className="muted">
              Tool error: {e}
            </p>
          ))}
        </section>
      )}

      {inv.decisions.length > 0 && (
        <section className="card" aria-label="Decisions">
          <h2>Human decisions</h2>
          <table>
            <tbody>
              {inv.decisions.map((d) => (
                <tr key={d.decided_at}>
                  <td>
                    <StatusBadge status={DECISION_STATUS[d.action]} />
                  </td>
                  <td>{d.analyst}</td>
                  <td>{fmtDate(d.decided_at)}</td>
                  <td>{d.note}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      <DecisionForm inv={inv} />
    </div>
  );
}
