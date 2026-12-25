import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { ApiError, createApi, type Investigation } from "../api";
import { App, makeQueryClient } from "../App";
import { AuthProvider, can, useAuth } from "../auth";
import { LoginPage } from "../pages/Login";

type Handler = (url: URL, init: RequestInit) => unknown;

function fakeFetch(routes: Record<string, Handler>, role = "manager") {
  return vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = new URL(String(input));
    const key = `${init.method ?? "GET"} ${url.pathname}`;
    if (key === "POST /auth/token") {
      const body = new URLSearchParams(String(init.body));
      if (body.get("password") !== "correct-horse-battery")
        return new Response(JSON.stringify({ detail: "incorrect username or password" }), { status: 401 });
      return Response.json({ access_token: "tok", token_type: "bearer", expires_in: 1800, role });
    }
    const handler = routes[key];
    if (!handler) return new Response(JSON.stringify({ detail: "not found" }), { status: 404 });
    return Response.json(handler(url, init));
  });
}

function renderApp(fetchImpl: typeof fetch, path = "/") {
  return render(
    <AuthProvider baseUrl="http://api.test" fetchImpl={fetchImpl}>
      <MemoryRouter initialEntries={[path]}>
        <App queryClient={makeQueryClient()} />
      </MemoryRouter>
    </AuthProvider>,
  );
}

async function signIn(user: ReturnType<typeof userEvent.setup>, username = "mgr", password = "correct-horse-battery") {
  await user.type(screen.getByLabelText("Username"), username);
  await user.type(screen.getByLabelText("Password"), password);
  await user.click(screen.getByRole("button", { name: "Sign in" }));
}

const dashboard = {
  total_alerts: 3,
  open_alerts: 2,
  closed_alerts: 1,
  status_counts: {},
  severity_distribution: { high: 1, medium: 2 },
  risk_distribution: { high: 1 },
  top_rules: [["structuring", 2]],
  avg_investigation_seconds: 95,
  false_positive_rate: 0.5,
  verified_rate: 1,
  model_agreement_rate: null,
};

const investigation = (startedBy: string): Investigation => ({
  investigation_id: "INV-1",
  alert_id: "AL-1",
  status: "awaiting_approval",
  started_by: startedBy,
  created_at: "2026-11-28T10:00:00Z",
  completed_at: null,
  decisions: [],
  result: {
    alert_id: "AL-1",
    investigation_id: "INV-1",
    status: "verified",
    attempts: 1,
    verification: { passed: true, failures: [] },
    guardrail_flags: { T9: ["ignore_instructions"] },
    evidence_errors: [],
    metrics: {},
    report: {
      alert_id: "AL-1",
      status: "verified",
      summary: "Deposits may indicate structuring.",
      risk_assessment: { score: 55, level: "medium", factors: [{ name: "rule:structuring", detail: "rule structuring fired", points: 20 }] },
      llm_risk_level: "high",
      supporting_evidence: [{ claim: "Five deposits of 9,500", txn_ids: ["T1"], citations: ["ctr:1:c1"] }],
      regulation_citations: [{ citation: "ctr:1:c1", doc: "ctr", page: 1, doc_type: "regulation", excerpt: "Structuring is..." }],
      confidence_score: 0.8,
      recommendation: "escalate",
    },
  },
});

function SignedInAs() {
  const { session } = useAuth();
  return session && <p>{`${session.username} is ${session.role}`}</p>;
}

describe("Argus dashboard", () => {
  it("shows a login error, then the dashboard with headline tiles after signing in", async () => {
    const user = userEvent.setup();
    renderApp(fakeFetch({ "GET /analytics/dashboard": () => dashboard }));
    await signIn(user, "mgr", "wrong-password-123");
    expect(await screen.findByRole("alert")).toHaveTextContent("401");
    await user.clear(screen.getByLabelText("Password"));
    await user.type(screen.getByLabelText("Password"), "correct-horse-battery");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("group", { name: "Total alerts" })).toHaveTextContent("3");
    expect(screen.getByRole("group", { name: "Avg investigation time" })).toHaveTextContent("95 s");
    expect(screen.getByRole("group", { name: "False-positive rate" })).toHaveTextContent("50.0%");
  });

  it("lets a manager decide, records the action, but hides the form from the starter", async () => {
    const user = userEvent.setup();
    const approvals: unknown[] = [];
    const fetchImpl = fakeFetch({
      "GET /investigations/INV-1": () => investigation("analyst1"),
      "POST /approvals": (_url, init) => {
        approvals.push(JSON.parse(String(init.body)));
        return { action: "escalate" };
      },
    });
    renderApp(fetchImpl, "/investigations/INV-1");
    await signIn(user);
    expect(await screen.findByText("Deposits may indicate structuring.")).toBeInTheDocument();
    expect(screen.getByText(/looks like a prompt injection/)).toBeInTheDocument();
    await user.click(screen.getByLabelText("Escalate (SAR consideration)"));
    await user.type(screen.getByLabelText(/Note/), "send to FIU");
    await user.click(screen.getByRole("button", { name: "Record decision" }));
    await waitFor(() =>
      expect(approvals).toEqual([{ investigation_id: "INV-1", decision: "escalate", note: "send to FIU" }]),
    );
  });

  it("applies the four-eyes rule in the UI", async () => {
    const user = userEvent.setup();
    renderApp(fakeFetch({ "GET /investigations/INV-1": () => investigation("mgr") }), "/investigations/INV-1");
    await signIn(user);
    expect(await screen.findByText(/another reviewer must decide/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Record decision" })).not.toBeInTheDocument();
  });

  it("hides write controls by role (auditor sees no 'Run detection rules')", async () => {
    const user = userEvent.setup();
    renderApp(fakeFetch({ "GET /alerts": () => [] }, "auditor"), "/alerts");
    await signIn(user, "aud");
    expect(await screen.findByText("No alerts match.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Run detection rules" })).not.toBeInTheDocument();
    expect(can("auditor", "audit:read")).toBe(true);
    expect(can("analyst", "approvals:write")).toBe(false);
    expect(can(null, "read")).toBe(false);
  });

  it("offers a one-click read-only login on public demo builds only", async () => {
    const user = userEvent.setup();
    const fetchImpl = fakeFetch({}, "auditor");
    const { unmount } = render(
      <AuthProvider baseUrl="http://api.test" fetchImpl={fetchImpl}>
        <LoginPage demo={{ username: "demo", password: "correct-horse-battery" }} />
        <SignedInAs />
      </AuthProvider>,
    );
    expect(document.body).not.toHaveTextContent("correct-horse-battery");
    await user.click(screen.getByRole("button", { name: "Use demo login" }));
    expect(await screen.findByText("demo is auditor")).toBeInTheDocument();
    unmount();

    renderApp(fakeFetch({}));
    expect(screen.queryByRole("button", { name: "Use demo login" })).not.toBeInTheDocument();
  });
});

describe("api client", () => {
  it("sends the bearer token, encodes ids, and surfaces API errors", async () => {
    const seen: { url: string; auth: string | null }[] = [];
    const onUnauthorized = vi.fn();
    const fetchImpl = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
      seen.push({ url: String(input), auth: new Headers(init.headers).get("Authorization") });
      return new Response(JSON.stringify({ detail: "expired" }), { status: 401 });
    });
    const api = createApi("http://api.test", () => "abc", onUnauthorized, fetchImpl);
    await expect(api.alert("AL/1")).rejects.toEqual(new ApiError(401, "expired"));
    expect(seen[0]).toEqual({ url: "http://api.test/alerts/AL%2F1", auth: "Bearer abc" });
    expect(onUnauthorized).toHaveBeenCalledOnce();
  });
});
