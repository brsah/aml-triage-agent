import { useQuery } from "@tanstack/react-query";
import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import type { Severity } from "../api";
import { useAuth } from "../auth";
import {
  ChartCard,
  ErrorBox,
  Loading,
  SEVERITY_COLOR,
  StatTile,
  fmtDuration,
  fmtPct,
} from "../components/ui";

const SEVERITIES: Severity[] = ["low", "medium", "high"];
const axis = { stroke: "var(--text-secondary)", fontSize: 12 };

export function DashboardPage() {
  const { api } = useAuth();
  const q = useQuery({ queryKey: ["dashboard"], queryFn: api.dashboard, refetchInterval: 30_000 });
  if (q.isPending) return <Loading />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const d = q.data;
  const severity = SEVERITIES.map((s) => ({ severity: s, alerts: d.severity_distribution[s] ?? 0 }));
  const risk = SEVERITIES.map((s) => ({ level: s, investigations: d.risk_distribution[s] ?? 0 }));
  const rules = d.top_rules.map(([rule, count]) => ({ rule, count }));

  return (
    <div className="stack">
      <h1>Dashboard</h1>
      <div className="grid tiles">
        <StatTile label="Total alerts" value={d.total_alerts} />
        <StatTile label="Open alerts" value={d.open_alerts} hint="open, investigating, awaiting decision" />
        <StatTile label="Closed alerts" value={d.closed_alerts} hint="approved, rejected, escalated" />
        <StatTile label="Avg investigation time" value={fmtDuration(d.avg_investigation_seconds)} hint="start → human decision" />
        <StatTile label="False-positive rate" value={fmtPct(d.false_positive_rate)} hint="decided alerts not escalated" />
        <StatTile label="Verified assessments" value={fmtPct(d.verified_rate)} hint="passed the hallucination verifier" />
      </div>
      <div className="grid charts">
        <ChartCard
          title="Alerts by severity"
          subtitle="Ordinal: lighter = lower severity"
          rows={severity}
          columns={[
            { key: "severity", label: "Severity" },
            { key: "alerts", label: "Alerts" },
          ]}
        >
          <ResponsiveContainer>
            <BarChart data={severity} barCategoryGap="30%">
              <CartesianGrid vertical={false} stroke="var(--grid)" />
              <XAxis dataKey="severity" tick={axis} axisLine={false} tickLine={false} />
              <YAxis allowDecimals={false} tick={axis} axisLine={false} tickLine={false} width={36} />
              <Tooltip cursor={{ fill: "var(--surface-2)" }} />
              <Bar dataKey="alerts" name="Alerts" radius={[4, 4, 0, 0]} label={{ position: "top", fill: "var(--text-primary)", fontSize: 12 }}>
                {severity.map((r) => (
                  <Cell key={r.severity} fill={SEVERITY_COLOR[r.severity]} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </ChartCard>
        <ChartCard
          title="Top triggered rules"
          rows={rules}
          columns={[
            { key: "rule", label: "Rule" },
            { key: "count", label: "Alerts" },
          ]}
        >
          <ResponsiveContainer>
            <BarChart data={rules} layout="vertical" margin={{ left: 40 }} barCategoryGap="25%">
              <CartesianGrid horizontal={false} stroke="var(--grid)" />
              <XAxis type="number" allowDecimals={false} tick={axis} axisLine={false} tickLine={false} />
              <YAxis type="category" dataKey="rule" tick={axis} axisLine={false} tickLine={false} width={130} />
              <Tooltip cursor={{ fill: "var(--surface-2)" }} />
              <Bar dataKey="count" name="Alerts" fill="var(--series-1)" radius={[0, 4, 4, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </ChartCard>
        <ChartCard
          title="Deterministic risk level of investigations"
          subtitle="Risk score computed in code before the LLM runs"
          rows={risk}
          columns={[
            { key: "level", label: "Risk level" },
            { key: "investigations", label: "Investigations" },
          ]}
        >
          <ResponsiveContainer>
            <BarChart data={risk} barCategoryGap="30%">
              <CartesianGrid vertical={false} stroke="var(--grid)" />
              <XAxis dataKey="level" tick={axis} axisLine={false} tickLine={false} />
              <YAxis allowDecimals={false} tick={axis} axisLine={false} tickLine={false} width={36} />
              <Tooltip cursor={{ fill: "var(--surface-2)" }} />
              <Bar dataKey="investigations" name="Investigations" radius={[4, 4, 0, 0]}>
                {risk.map((r) => (
                  <Cell key={r.level} fill={SEVERITY_COLOR[r.level]} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </ChartCard>
      </div>
    </div>
  );
}
