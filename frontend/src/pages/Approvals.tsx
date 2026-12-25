import { useQuery } from "@tanstack/react-query";

import { useAuth } from "../auth";
import { ErrorBox, Loading, PageHead } from "../components/ui";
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
      <PageHead
        title="Approvals"
        note={`Investigations paused for a human decision. ${
          can("approvals:write")
            ? "Open one to approve, reject, escalate, or request more information. You cannot decide investigations you started (four-eyes rule)."
            : `Your role (${session?.role}) can view but not decide.`
        }`}
      />
      {q.isPending ? <Loading /> : q.isError ? <ErrorBox error={q.error} /> : <InvestigationTable rows={q.data} />}
    </div>
  );
}
