// Typed client for the Argus API. Types mirror the backend's pydantic response models.
// The bearer token lives in memory only (never localStorage) to limit XSS blast radius.

export type Role = "admin" | "analyst" | "manager" | "auditor";
export type Severity = "low" | "medium" | "high";
export type ApprovalAction = "approve" | "reject" | "escalate" | "request_more_information";

export interface RuleHit {
  rule_id: string;
  account_id: string;
  txn_ids: string[];
  explanation: string;
  total_amount: number;
}

export interface Alert {
  alert_id: string;
  account_id: string;
  rule_ids: string[];
  hits: RuleHit[];
  total_amount: number;
  priority: number;
  severity: Severity;
  status: string;
  created_at: string;
}

export interface RiskFactor {
  name: string;
  detail: string;
  points: number;
}

export interface Citation {
  citation: string;
  doc: string;
  page: number;
  doc_type: "regulation" | "policy";
  excerpt: string;
}

export interface Report {
  alert_id: string;
  status: "verified" | "unverified";
  summary: string;
  risk_assessment: { score: number; level: Severity; factors: RiskFactor[] };
  llm_risk_level: Severity | null;
  supporting_evidence: { claim: string; txn_ids: string[]; citations: string[] }[];
  regulation_citations: Citation[];
  confidence_score: number | null;
  recommendation: "close" | "monitor" | "escalate" | null;
}

export interface Decision {
  alert_id: string;
  investigation_id: string;
  action: ApprovalAction;
  analyst: string;
  note: string;
  status: "verified" | "unverified";
  decided_at: string;
}

export interface TriageResult {
  alert_id: string;
  investigation_id: string;
  status: "verified" | "unverified";
  attempts: number;
  verification: { passed: boolean; failures: { code: string; detail: string }[] };
  guardrail_flags: Record<string, string[]>;
  evidence_errors: string[];
  metrics: Record<string, unknown>;
  report: Report | null;
}

export interface Investigation {
  investigation_id: string;
  alert_id: string;
  status: string;
  started_by: string;
  result: TriageResult | null;
  decisions: Decision[];
  created_at: string;
  completed_at: string | null;
}

export interface AlertDetail extends Alert {
  latest_investigation: Investigation | null;
}

export interface RetrievedChunk {
  chunk_id: string;
  doc: string;
  page: number;
  text: string;
  doc_type: "regulation" | "policy";
  score: number;
}

export interface Dashboard {
  total_alerts: number;
  open_alerts: number;
  closed_alerts: number;
  status_counts: Record<string, number>;
  severity_distribution: Partial<Record<Severity, number>>;
  risk_distribution: Partial<Record<Severity, number>>;
  top_rules: [string, number][];
  avg_investigation_seconds: number | null;
  false_positive_rate: number | null;
  verified_rate: number | null;
  model_agreement_rate: number | null;
}

export interface DailyPoint {
  day: string;
  alerts: number;
  high_severity_alerts: number;
  decisions: number;
  avg_risk_score: number | null;
  avg_resolution_hours: number | null;
}

export interface Trends {
  days: DailyPoint[];
  decisions_by_analyst: Record<string, number>;
  decisions_by_action: Record<string, number>;
}

export interface AuditEvent {
  event_id: number;
  actor: string;
  activity: string;
  timestamp: string;
  details: Record<string, unknown>;
}

export interface User {
  username: string;
  role: Role;
  is_active: boolean;
  created_at: string | null;
}

export interface ModelInfo {
  version: string;
  trained_at: string;
  metrics: Record<string, number>;
  data: string;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export interface Api {
  login(username: string, password: string): Promise<{ access_token: string; role: Role; expires_in: number }>;
  me(): Promise<User>;
  alerts(params?: { status?: string; severity?: string; limit?: number }): Promise<Alert[]>;
  alert(id: string): Promise<AlertDetail>;
  generateAlerts(): Promise<{ created: string[] }>;
  startInvestigation(alertId: string): Promise<{ investigation_id: string; status: string }>;
  investigations(params?: { status?: string; limit?: number }): Promise<Investigation[]>;
  investigation(id: string): Promise<Investigation>;
  approve(investigationId: string, decision: ApprovalAction, note: string): Promise<Decision>;
  searchEvidence(q: string, docType?: string): Promise<{ chunks: RetrievedChunk[]; no_answer: boolean }>;
  dashboard(): Promise<Dashboard>;
  trends(days: number): Promise<Trends>;
  audit(limit?: number): Promise<AuditEvent[]>;
  config(): Promise<{ effective: Record<string, unknown>; overrides: Record<string, unknown> }>;
  setConfig(key: string, value: unknown): Promise<{ key: string; value: unknown }>;
  users(): Promise<User[]>;
  createUser(username: string, password: string, role: Role): Promise<User>;
  model(): Promise<ModelInfo>;
  score(): Promise<{ customers_scored: number; model_version: string }>;
}

function query(params: Record<string, string | number | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "") q.set(k, String(v));
  const s = q.toString();
  return s ? `?${s}` : "";
}

export function createApi(
  baseUrl: string,
  getToken: () => string | null,
  onUnauthorized: () => void,
  fetchImpl: typeof fetch = (...args) => fetch(...args),
): Api {
  async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const headers = new Headers(init.headers);
    const token = getToken();
    if (token) headers.set("Authorization", `Bearer ${token}`);
    if (init.body && typeof init.body === "string") headers.set("Content-Type", "application/json");
    const resp = await fetchImpl(`${baseUrl}${path}`, { ...init, headers });
    if (resp.status === 401 && token) onUnauthorized();
    if (!resp.ok) {
      let detail = resp.statusText;
      try {
        const body = (await resp.json()) as { detail?: unknown };
        detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
      } catch {
        /* non-JSON error body */
      }
      throw new ApiError(resp.status, detail);
    }
    return (await resp.json()) as T;
  }
  const post = <T>(path: string, body?: unknown) =>
    request<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

  return {
    login: (username, password) =>
      request("/auth/token", {
        method: "POST",
        body: new URLSearchParams({ username, password }),
      }),
    me: () => request("/auth/me"),
    alerts: (p = {}) => request(`/alerts${query(p)}`),
    alert: (id) => request(`/alerts/${encodeURIComponent(id)}`),
    generateAlerts: () => post("/alerts/generate"),
    startInvestigation: (alertId) => post("/investigations/start", { alert_id: alertId }),
    investigations: (p = {}) => request(`/investigations${query(p)}`),
    investigation: (id) => request(`/investigations/${encodeURIComponent(id)}`),
    approve: (investigationId, decision, note) =>
      post("/approvals", { investigation_id: investigationId, decision, note }),
    searchEvidence: (q, docType) => request(`/evidence/search${query({ q, doc_type: docType, k: 8 })}`),
    dashboard: () => request("/analytics/dashboard"),
    trends: (days) => request(`/analytics/trends${query({ days })}`),
    audit: (limit = 200) => request(`/audit${query({ limit })}`),
    config: () => request("/config"),
    setConfig: (key, value) => request("/config", { method: "PUT", body: JSON.stringify({ key, value }) }),
    users: () => request("/users"),
    createUser: (username, password, role) => post("/users", { username, password, role }),
    model: () => request("/model"),
    score: () => post("/risk/score"),
  };
}
