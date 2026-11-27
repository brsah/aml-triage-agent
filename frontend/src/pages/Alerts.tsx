import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { useAuth } from "../auth";
import { ErrorBox, Loading, SeverityBadge, StatusBadge, fmtMoney } from "../components/ui";

const STATUSES = ["", "open", "investigating", "awaiting_approval", "pending_information", "approved", "rejected", "escalated"];

export function AlertsPage() {
  const { api, can } = useAuth();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [status, setStatus] = useState("");
  const [severity, setSeverity] = useState("");
  const alerts = useQuery({
    queryKey: ["alerts", status, severity],
    queryFn: () => api.alerts({ status, severity, limit: 200 }),
  });
  const generate = useMutation({
    mutationFn: api.generateAlerts,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["alerts"] }),
  });
  const start = useMutation({
    mutationFn: (alertId: string) => api.startInvestigation(alertId),
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: ["alerts"] });
      navigate(`/investigations/${res.investigation_id}`);
    },
  });

  return (
    <div className="stack">
      <h1>Alerts</h1>
      <div className="row">
        <label>
          Status{" "}
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {s || "all"}
              </option>
            ))}
          </select>
        </label>
        <label>
          Severity{" "}
          <select value={severity} onChange={(e) => setSeverity(e.target.value)}>
            <option value="">all</option>
            <option value="high">high</option>
            <option value="medium">medium</option>
            <option value="low">low</option>
          </select>
        </label>
        {can("alerts:generate") && (
          <button className="primary" onClick={() => generate.mutate()} disabled={generate.isPending}>
            {generate.isPending ? "Running rules…" : "Run detection rules"}
          </button>
        )}
        {generate.isSuccess && <span className="ok">{generate.data.created.length} new alert(s)</span>}
      </div>
      {generate.isError && <ErrorBox error={generate.error} />}
      {start.isError && <ErrorBox error={start.error} />}
      {alerts.isPending ? (
        <Loading />
      ) : alerts.isError ? (
        <ErrorBox error={alerts.error} />
      ) : (
        <div className="card">
          <table>
            <thead>
              <tr>
                <th>Alert</th>
                <th>Account</th>
                <th>Rules</th>
                <th>Severity</th>
                <th>Status</th>
                <th className="num">Flagged total</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {alerts.data.map((a) => (
                <tr key={a.alert_id}>
                  <td>
                    <code>{a.alert_id}</code>
                    <div className="muted" style={{ fontSize: "0.8rem" }}>{a.hits[0]?.explanation}</div>
                  </td>
                  <td>{a.account_id}</td>
                  <td>{a.rule_ids.join(", ")}</td>
                  <td>
                    <SeverityBadge severity={a.severity} />
                  </td>
                  <td>
                    <StatusBadge status={a.status} />
                  </td>
                  <td className="num">{fmtMoney(a.total_amount)}</td>
                  <td>
                    {can("investigations:start") && ["open", "pending_information"].includes(a.status) && (
                      <button onClick={() => start.mutate(a.alert_id)} disabled={start.isPending}>
                        Investigate
                      </button>
                    )}
                  </td>
                </tr>
              ))}
              {alerts.data.length === 0 && (
                <tr>
                  <td colSpan={7} className="muted">
                    No alerts match.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
