import { useQuery } from "@tanstack/react-query";

import { useAuth } from "../auth";
import { ErrorBox, Loading } from "../components/ui";
import { InvestigationTable } from "./Investigations";

export function ApprovalsPage() {
  const { api, can, session } = useAuth();
  const q = useQuery({
    queryKey: ["investigations", "awaiting_approval"],
    queryFn: () => api.investigations({ status: "awaiting_approval", limit: 200 }),
    refetchInterval: 10_000,
  });
  return (
    <div className="stack">
      <h1>Approvals</h1>
      <p className="muted">
        Investigations paused for a human decision. {can("approvals:write")
          ? "Open one to approve, reject, escalate, or request more information. You cannot decide investigations you started (four-eyes rule)."
          : `Your role (${session?.role}) can view but not decide.`}
      </p>
      {q.isPending ? <Loading /> : q.isError ? <ErrorBox error={q.error} /> : <InvestigationTable rows={q.data} />}
    </div>
  );
}
