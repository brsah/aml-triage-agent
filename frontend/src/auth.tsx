import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from "react";

import { createApi, type Api, type Role } from "./api";

// Mirrors argus.auth.rbac.ROLE_PERMISSIONS. The server is the authority; this only hides
// controls a role cannot use.
export type Permission =
  | "read"
  | "transactions:write"
  | "alerts:generate"
  | "investigations:start"
  | "approvals:write"
  | "audit:read"
  | "config:write"
  | "users:write";

const ROLE_PERMISSIONS: Record<Role, Permission[]> = {
  admin: [
    "read",
    "transactions:write",
    "alerts:generate",
    "investigations:start",
    "approvals:write",
    "audit:read",
    "config:write",
    "users:write",
  ],
  analyst: ["read", "alerts:generate", "investigations:start"],
  manager: ["read", "approvals:write"],
  auditor: ["read", "audit:read"],
};

export function can(role: Role | null, permission: Permission): boolean {
  return role !== null && ROLE_PERMISSIONS[role].includes(permission);
}

interface Session {
  username: string;
  role: Role;
}

interface AuthState {
  api: Api;
  session: Session | null;
  login(username: string, password: string): Promise<void>;
  logout(): void;
  can(permission: Permission): boolean;
}

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({
  children,
  baseUrl,
  fetchImpl,
}: {
  children: ReactNode;
  baseUrl: string;
  fetchImpl?: typeof fetch;
}) {
  const token = useRef<string | null>(null);
  const [session, setSession] = useState<Session | null>(null);
  const logout = useCallback(() => {
    token.current = null;
    setSession(null);
  }, []);
  const api = useMemo(
    () => createApi(baseUrl, () => token.current, logout, fetchImpl),
    [baseUrl, logout, fetchImpl],
  );
  const login = useCallback(
    async (username: string, password: string) => {
      const res = await api.login(username, password);
      token.current = res.access_token;
      setSession({ username: username.trim().toLowerCase(), role: res.role });
    },
    [api],
  );
  const value = useMemo<AuthState>(
    () => ({
      api,
      session,
      login,
      logout,
      can: (p) => can(session?.role ?? null, p),
    }),
    [api, session, login, logout],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth outside AuthProvider");
  return ctx;
}
