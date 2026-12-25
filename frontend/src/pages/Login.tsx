import { useState, type FormEvent } from "react";

import { useAuth } from "../auth";
import { Brand, FlowPicture } from "../components/art";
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

  async function signIn(name: string, secret: string) {
    setBusy(true);
    setError(null);
    try {
      await login(name, secret);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    void signIn(username, password);
  }

  return (
    <div className="sign-in">
      <section className="sign-in-picture" aria-label="Argus AI">
        <div>
          <Brand />
          <p className="line">Agentic financial crime investigation</p>
          <FlowPicture />
        </div>
      </section>
      <main className="sign-in-form">
        <div>
          <h1>Sign in</h1>
          {demo && (
            <>
              <button className="primary" type="button" disabled={busy} onClick={() => void signIn(demo.username, demo.password)}>
                Use demo login
              </button>
              <div className="or">or use your account</div>
            </>
          )}
          <form className="stack" onSubmit={submit} aria-label="Sign in">
            <label className="field">
              Username
              <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" required />
            </label>
            <label className="field">
              Password
              <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
            </label>
            {error != null && <ErrorBox error={error} />}
            <button className={demo ? undefined : "primary"} type="submit" disabled={busy}>
              {busy ? "Signing in…" : "Sign in"}
            </button>
          </form>
        </div>
      </main>
    </div>
  );
}
