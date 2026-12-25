import { useState, type ReactNode } from "react";

import { ApiError } from "../api";

export const fmtMoney = (n: number) =>
  n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const fmtPct = (x: number | null | undefined) => (x == null ? "–" : `${(x * 100).toFixed(1)}%`);
export const fmtDate = (s: string | null | undefined) => (s ? new Date(s).toLocaleString() : "–");
export function fmtDuration(seconds: number | null | undefined): string {
  if (seconds == null) return "–";
  if (seconds < 120) return `${Math.round(seconds)} s`;
  if (seconds < 7200) return `${Math.round(seconds / 60)} min`;
  return `${(seconds / 3600).toFixed(1)} h`;
}

/** Title of a page, a line about it, and controls on the right. */
export function PageHead({ title, note, children }: { title: ReactNode; note?: ReactNode; children?: ReactNode }) {
  return (
    <header className="page-head">
      <div>
        <h1>{title}</h1>
        {note && <p>{note}</p>}
      </div>
      {children}
    </header>
  );
}

/** "awaiting_approval" -> "Awaiting approval" */
export const words = (name: string) => {
  const text = name.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
};

export function StatTile({ label, value, hint }: { label: string; value: ReactNode; hint?: string }) {
  return (
    <div className="card tile" role="group" aria-label={label}>
      <div className="label">{label}</div>
      <div className="value">{value}</div>
      {hint && <div className="hint">{hint}</div>}
    </div>
  );
}

// Status colours are reserved and always paired with a glyph + label (never colour alone).
const STATUS: Record<string, { color: string; glyph: string; label: string }> = {
  open: { color: "var(--status-warning)", glyph: "●", label: "Open" },
  investigating: { color: "var(--seq-450)", glyph: "◔", label: "Investigating" },
  running: { color: "var(--seq-450)", glyph: "◔", label: "Running" },
  awaiting_approval: { color: "var(--status-serious)", glyph: "◑", label: "Awaiting approval" },
  pending_information: { color: "var(--status-warning)", glyph: "?", label: "More info requested" },
  approved: { color: "var(--status-good)", glyph: "✓", label: "Approved" },
  rejected: { color: "var(--text-secondary)", glyph: "✕", label: "Rejected" },
  escalated: { color: "var(--status-critical)", glyph: "▲", label: "Escalated" },
  failed: { color: "var(--status-critical)", glyph: "!", label: "Failed" },
  verified: { color: "var(--status-good)", glyph: "✓", label: "Verified" },
  unverified: { color: "var(--status-critical)", glyph: "!", label: "Unverified" },
};

export function StatusBadge({ status }: { status: string }) {
  const s = STATUS[status] ?? { color: "var(--border)", glyph: "•", label: words(status) };
  return (
    <span className="badge">
      <span aria-hidden="true" style={{ color: s.color }}>
        {s.glyph}
      </span>
      {s.label}
    </span>
  );
}

// Severity is ordinal: one sequential ramp, light -> dark.
export const SEVERITY_COLOR = { low: "var(--seq-250)", medium: "var(--seq-450)", high: "var(--seq-650)" };

export function SeverityBadge({ severity }: { severity: keyof typeof SEVERITY_COLOR }) {
  return (
    <span className="badge">
      <span className="dot" style={{ background: SEVERITY_COLOR[severity] }} aria-hidden="true" />
      {words(severity)}
    </span>
  );
}

export function ErrorBox({ error }: { error: unknown }) {
  const message = error instanceof ApiError ? `${error.status}: ${error.message}` : String(error);
  return (
    <p role="alert" className="error">
      {message}
    </p>
  );
}

export function Loading() {
  return (
    <p className="loading" role="status">
      Loading…
    </p>
  );
}

/** Chart with a title, an optional subtitle, and a "Show table" toggle (accessible view). */
export function ChartCard<Row extends object>({
  title,
  subtitle,
  rows,
  columns,
  children,
}: {
  title: string;
  subtitle?: string;
  rows: Row[];
  columns: { key: keyof Row & string; label: string; format?: (v: Row[keyof Row]) => string }[];
  children: ReactNode;
}) {
  const [table, setTable] = useState(false);
  return (
    <section className="card" aria-label={title}>
      <div className="chart-toolbar">
        <div>
          <h2>{title}</h2>
          {subtitle && <div className="muted small">{subtitle}</div>}
        </div>
        <button className="linkish" onClick={() => setTable((t) => !t)} aria-pressed={table}>
          {table ? "Show chart" : "Show table"}
        </button>
      </div>
      {table ? (
        <table>
          <thead>
            <tr>
              {columns.map((c) => (
                <th key={c.key}>{c.label}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>
                {columns.map((c) => (
                  <td key={c.key}>{c.format ? c.format(r[c.key]) : String(r[c.key] ?? "–")}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      ) : rows.length === 0 ? (
        <p className="muted">No data yet.</p>
      ) : (
        <div style={{ width: "100%", height: 260 }}>{children}</div>
      )}
    </section>
  );
}
