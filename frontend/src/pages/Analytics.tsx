import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { useAuth } from "../auth";
import { ChartCard, ErrorBox, Loading, PageHead, StatTile, fmtPct } from "../components/ui";

const axis = { fill: "var(--text-secondary)", fontSize: 13 };
const shortDay = (d: string) => d.slice(5);
const line = { strokeWidth: 2, dot: false, activeDot: { r: 4 }, isAnimationActive: false, connectNulls: true };

export function AnalyticsPage() {
  const { api } = useAuth();
  const [days, setDays] = useState(30);
  const trends = useQuery({ queryKey: ["trends", days], queryFn: () => api.trends(days) });
  const dash = useQuery({ queryKey: ["dashboard"], queryFn: api.dashboard });
  if (trends.isPending || dash.isPending) return <Loading />;
  if (trends.isError) return <ErrorBox error={trends.error} />;
  if (dash.isError) return <ErrorBox error={dash.error} />;
  const t = trends.data;
  const analysts = Object.entries(t.decisions_by_analyst).map(([analyst, decisions]) => ({ analyst, decisions }));

  return (
    <div className="stack">
      <PageHead title="Analytics" note="Trends in alerts, risk and human decisions.">
        <label className="field">
          Range
          <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
            <option value={7}>Last 7 days</option>
            <option value={30}>Last 30 days</option>
            <option value={90}>Last 90 days</option>
          </select>
        </label>
      </PageHead>
      <div className="grid tiles">
        <StatTile label="Model agreement" value={fmtPct(dash.data.model_agreement_rate)} hint="approve ÷ (approve + reject)" />
        <StatTile label="Verified assessments" value={fmtPct(dash.data.verified_rate)} />
        <StatTile label="False-positive rate" value={fmtPct(dash.data.false_positive_rate)} />
      </div>
      <div className="grid charts">
        <ChartCard
          title="Alert trend"
          subtitle="Alerts created per day; high severity is a subset"
          rows={t.days}
          columns={[
            { key: "day", label: "Day" },
            { key: "alerts", label: "All alerts" },
            { key: "high_severity_alerts", label: "High severity" },
          ]}
        >
          <ResponsiveContainer>
            <LineChart data={t.days}>
              <CartesianGrid vertical={false} stroke="var(--grid)" />
              <XAxis dataKey="day" tickFormatter={shortDay} tick={axis} axisLine={false} tickLine={false} minTickGap={24} />
              <YAxis allowDecimals={false} tick={axis} axisLine={false} tickLine={false} width={36} />
              <Tooltip />
              <Legend />
              <Line {...line} dataKey="alerts" name="All alerts" stroke="var(--series-1)" />
              <Line {...line} dataKey="high_severity_alerts" name="High severity" stroke="var(--series-2)" />
            </LineChart>
          </ResponsiveContainer>
        </ChartCard>
        <ChartCard
          title="Average deterministic risk score"
          subtitle="Mean 0–100 score of investigations started that day"
          rows={t.days}
          columns={[
            { key: "day", label: "Day" },
            { key: "avg_risk_score", label: "Avg risk score" },
          ]}
        >
          <ResponsiveContainer>
            <LineChart data={t.days}>
              <CartesianGrid vertical={false} stroke="var(--grid)" />
              <XAxis dataKey="day" tickFormatter={shortDay} tick={axis} axisLine={false} tickLine={false} minTickGap={24} />
              <YAxis domain={[0, 100]} tick={axis} axisLine={false} tickLine={false} width={36} />
              <Tooltip />
              <Line {...line} dataKey="avg_risk_score" name="Avg risk score" stroke="var(--series-1)" />
            </LineChart>
          </ResponsiveContainer>
        </ChartCard>
        <ChartCard
          title="Alert resolution time"
          subtitle="Mean hours from investigation start to human decision"
          rows={t.days}
          columns={[
            { key: "day", label: "Day" },
            { key: "avg_resolution_hours", label: "Avg hours" },
          ]}
        >
          <ResponsiveContainer>
            <LineChart data={t.days}>
              <CartesianGrid vertical={false} stroke="var(--grid)" />
              <XAxis dataKey="day" tickFormatter={shortDay} tick={axis} axisLine={false} tickLine={false} minTickGap={24} />
              <YAxis tick={axis} axisLine={false} tickLine={false} width={36} />
              <Tooltip />
              <Line {...line} dataKey="avg_resolution_hours" name="Avg hours" stroke="var(--series-1)" />
            </LineChart>
          </ResponsiveContainer>
        </ChartCard>
        <ChartCard
          title="Investigator productivity"
          subtitle={`Decisions recorded per reviewer (last ${days} days of data loaded)`}
          rows={analysts}
          columns={[
            { key: "analyst", label: "Reviewer" },
            { key: "decisions", label: "Decisions" },
          ]}
        >
          <ResponsiveContainer>
            <BarChart data={analysts} barCategoryGap="30%">
              <CartesianGrid vertical={false} stroke="var(--grid)" />
              <XAxis dataKey="analyst" tick={axis} axisLine={false} tickLine={false} />
              <YAxis allowDecimals={false} tick={axis} axisLine={false} tickLine={false} width={36} />
              <Tooltip cursor={{ fill: "var(--surface-2)" }} />
              <Bar dataKey="decisions" name="Decisions" fill="var(--series-1)" radius={[4, 4, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </ChartCard>
      </div>
    </div>
  );
}
