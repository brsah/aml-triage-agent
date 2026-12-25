import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import type { Investigation } from "../api";
import { useAuth } from "../auth";
import { ErrorBox, Loading, PageHead, StatusBadge, fmtDate, words } from "../components/ui";

export function InvestigationTable({ rows }: { rows: Investigation[] }) {
  return (
    <div className="card table-card">
      <table>
        <thead>
          <tr>
            <th>Investigation</th>
            <th>Alert</th>
            <th>Status</th>
            <th>Verification</th>
            <th>Recommendation</th>
            <th>Started by</th>
            <th>Started</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((i) => (
            <tr key={i.investigation_id}>
              <td>
                <Link to={`/investigations/${i.investigation_id}`}>
                  <code>{i.investigation_id}</code>
                </Link>
              </td>
              <td>
                <code>{i.alert_id}</code>
              </td>
              <td>
                <StatusBadge status={i.status} />
              </td>
              <td>{i.result ? <StatusBadge status={i.result.status} /> : "–"}</td>
              <td>{i.result?.report?.recommendation ? words(i.result.report.recommendation) : "–"}</td>
              <td>{i.started_by}</td>
              <td>{fmtDate(i.created_at)}</td>
            </tr>
          ))}
          {rows.length === 0 && (
            <tr>
              <td colSpan={7} className="muted">
                Nothing here yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}

export function InvestigationsPage() {
  const { api } = useAuth();
  const [status, setStatus] = useState("");
  const q = useQuery({
    queryKey: ["investigations", status],
    queryFn: () => api.investigations({ status, limit: 200 }),
    refetchInterval: 10_000,
  });
  return (
    <div className="stack">
      <PageHead title="Investigations" note="What the agent found, and what people decided." />
      <label className="field" style={{ justifyContent: "start" }}>
        Status
        <select value={status} onChange={(e) => setStatus(e.target.value)}>
          {["", "running", "awaiting_approval", "approved", "rejected", "escalated", "pending_information", "failed"].map((s) => (
            <option key={s} value={s}>
              {s ? words(s) : "All"}
            </option>
          ))}
        </select>
      </label>
      {q.isPending ? <Loading /> : q.isError ? <ErrorBox error={q.error} /> : <InvestigationTable rows={q.data} />}
    </div>
  );
}
