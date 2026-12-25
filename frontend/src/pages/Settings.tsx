import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import type { Role } from "../api";
import { useAuth } from "../auth";
import { ErrorBox, Loading, PageHead, fmtDate, words } from "../components/ui";

function ConfigSection() {
  const { api, can } = useAuth();
  const qc = useQueryClient();
  const cfg = useQuery({ queryKey: ["config"], queryFn: api.config });
  const [edit, setEdit] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: ({ key, value }: { key: string; value: unknown }) => api.setConfig(key, value),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["config"] }),
  });
  if (cfg.isPending) return <Loading />;
  if (cfg.isError) return <ErrorBox error={cfg.error} />;
  const writable = can("config:write");
  return (
    <section className="card stack" aria-label="Detection thresholds">
      <h2>Detection thresholds</h2>
      <p className="muted">Changes apply to the next rule run and are recorded in the audit trail.</p>
      {save.isError && <ErrorBox error={save.error} />}
      <table>
        <thead>
          <tr>
            <th>Setting</th>
            <th>Effective value</th>
            {writable && <th>New value</th>}
          </tr>
        </thead>
        <tbody>
          {Object.entries(cfg.data.effective).map(([key, value]) => (
            <tr key={key}>
              <td>
                <code>{key}</code>
                {key in cfg.data.overrides && <span className="badge" style={{ marginLeft: 6 }}>override</span>}
              </td>
              <td>{JSON.stringify(value)}</td>
              {writable && (
                <td>
                  <form
                    className="row"
                    onSubmit={(e) => {
                      e.preventDefault();
                      const raw = edit[key] ?? "";
                      let parsed: unknown = raw;
                      try {
                        parsed = JSON.parse(raw);
                      } catch {
                        /* send as string; the server validates the type */
                      }
                      save.mutate({ key, value: parsed });
                    }}
                  >
                    <input aria-label={`New value for ${key}`} value={edit[key] ?? ""} onChange={(e) => setEdit({ ...edit, [key]: e.target.value })} style={{ width: 140 }} />
                    <button type="submit" disabled={!edit[key]}>
                      Save
                    </button>
                  </form>
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function ModelSection() {
  const { api, can } = useAuth();
  const model = useQuery({ queryKey: ["model"], queryFn: api.model, retry: false });
  const score = useMutation({ mutationFn: api.score });
  return (
    <section className="card stack" aria-label="Risk model">
      <h2>Risk model (XGBoost)</h2>
      {model.isError ? (
        <p className="muted">No trained model loaded.</p>
      ) : model.data ? (
        <>
          <p>
            Version <code>{model.data.version}</code>, trained {fmtDate(model.data.trained_at)}.
          </p>
          <p className="muted">{model.data.data}</p>
          <table>
            <tbody>
              {Object.entries(model.data.metrics).map(([k, v]) => (
                <tr key={k}>
                  <td>{k}</td>
                  <td className="num">{v}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="muted">Holdout metrics on synthetic data; not production performance.</p>
          {can("alerts:generate") && (
            <div className="row">
              <button onClick={() => score.mutate()} disabled={score.isPending}>
                Re-score customers
              </button>
              {score.data && <span className="ok">{score.data.customers_scored} customers scored</span>}
              {score.isError && <ErrorBox error={score.error} />}
            </div>
          )}
        </>
      ) : (
        <Loading />
      )}
    </section>
  );
}

function UsersSection() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const users = useQuery({ queryKey: ["users"], queryFn: api.users });
  const [form, setForm] = useState({ username: "", password: "", role: "analyst" as Role });
  const create = useMutation({
    mutationFn: () => api.createUser(form.username, form.password, form.role),
    onSuccess: () => {
      setForm({ username: "", password: "", role: "analyst" });
      qc.invalidateQueries({ queryKey: ["users"] });
    },
  });
  function submit(e: FormEvent) {
    e.preventDefault();
    create.mutate();
  }
  return (
    <section className="card stack" aria-label="Users">
      <h2>Users</h2>
      {users.isPending ? (
        <Loading />
      ) : users.isError ? (
        <ErrorBox error={users.error} />
      ) : (
        <table>
          <tbody>
            {users.data.map((u) => (
              <tr key={u.username}>
                <td>{u.username}</td>
                <td>{words(u.role)}</td>
                <td>{u.is_active ? "Active" : "Disabled"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <form className="row" onSubmit={submit} aria-label="Create user">
        <input aria-label="Username" placeholder="username" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} required />
        <input aria-label="Password" type="password" placeholder="password (12+ chars)" minLength={12} value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} required />
        <select aria-label="Role" value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value as Role })}>
          {(["analyst", "manager", "auditor", "admin"] as Role[]).map((r) => (
            <option key={r}>{r}</option>
          ))}
        </select>
        <button type="submit" disabled={create.isPending}>
          Create
        </button>
      </form>
      {create.isError && <ErrorBox error={create.error} />}
    </section>
  );
}

function AuditSection() {
  const { api } = useAuth();
  const audit = useQuery({ queryKey: ["audit"], queryFn: () => api.audit(200) });
  return (
    <section className="card" aria-label="Audit trail" style={{ overflowX: "auto" }}>
      <h2>Audit trail (append-only)</h2>
      {audit.isPending ? (
        <Loading />
      ) : audit.isError ? (
        <ErrorBox error={audit.error} />
      ) : (
        <table>
          <thead>
            <tr>
              <th>#</th>
              <th>When</th>
              <th>Actor</th>
              <th>Activity</th>
              <th>Details</th>
            </tr>
          </thead>
          <tbody>
            {audit.data.map((e) => (
              <tr key={e.event_id}>
                <td>{e.event_id}</td>
                <td>{fmtDate(e.timestamp)}</td>
                <td>{e.actor}</td>
                <td>{e.activity}</td>
                <td>
                  <code className="small" style={{ overflowWrap: "anywhere" }}>{JSON.stringify(e.details)}</code>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

export function SettingsPage() {
  const { can } = useAuth();
  return (
    <div className="stack">
      <PageHead title="Settings" note="Detection thresholds, the risk model and the audit trail." />
      <ConfigSection />
      <ModelSection />
      {can("users:write") && <UsersSection />}
      {can("audit:read") && <AuditSection />}
    </div>
  );
}
