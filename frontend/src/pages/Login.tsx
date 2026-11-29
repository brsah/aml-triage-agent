import { useState, type FormEvent } from "react";

import { useAuth } from "../auth";
import { ErrorBox } from "../components/ui";

export interface DemoLogin {
  username: string;
  password: string;
}

/** Public demo deployments bake a read-only login into the build (VITE_DEMO_*). */
function demoFromEnv(): DemoLogin | undefined {
  const password = import.meta.env.VITE_DEMO_PASSWORD as string | undefined;
  if (!password) return undefined;
  const username = (import.meta.env.VITE_DEMO_USERNAME as string | undefined) || "demo";
  return { username, password };
}

export function LoginPage({ demo = demoFromEnv() }: { demo?: DemoLogin }) {
  const { login } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(username, password);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div style={{ display: "grid", placeItems: "center", minHeight: "100vh" }}>
      <form className="card stack" onSubmit={submit} style={{ width: 340 }} aria-label="Sign in">
        <h1>Argus AI</h1>
        <p className="muted">Agentic financial crime investigation</p>
        {demo && (
          <div className="stack" role="note" aria-label="Demo account">
            <p className="muted">
              Public demo with synthetic data. Read-only account: <code>{demo.username}</code> /{" "}
              <code>{demo.password}</code>
            </p>
            <button
              type="button"
              onClick={() => {
                setUsername(demo.username);
                setPassword(demo.password);
              }}
            >
              Use demo login
            </button>
          </div>
        )}
        <label>
          Username
          <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" required style={{ width: "100%" }} />
        </label>
        <label>
          Password
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required style={{ width: "100%" }} />
        </label>
        {error != null && <ErrorBox error={error} />}
        <button className="primary" type="submit" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}
