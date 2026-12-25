import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { useAuth } from "../auth";
import { ErrorBox, PageHead, words } from "../components/ui";

export function EvidencePage() {
  const { api } = useAuth();
  const [q, setQ] = useState("");
  const [docType, setDocType] = useState("");
  const search = useMutation({ mutationFn: () => api.searchEvidence(q, docType || undefined) });

  function submit(e: FormEvent) {
    e.preventDefault();
    if (q.trim().length >= 3) search.mutate();
  }

  return (
    <div className="stack">
      <PageHead
        title="Evidence Explorer"
        note="Semantic search (pgvector) over indexed regulations and internal policies: the same retrieval the agent uses."
      />
      <form className="card row" onSubmit={submit} role="search">
        <input
          aria-label="Search query"
          placeholder="e.g. funnel account red flags"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          minLength={3}
          maxLength={500}
          style={{ flex: 1, minWidth: 220 }}
        />
        <select aria-label="Document type" value={docType} onChange={(e) => setDocType(e.target.value)}>
          <option value="">All documents</option>
          <option value="regulation">Regulations</option>
          <option value="policy">Internal policies</option>
        </select>
        <button className="primary" type="submit" disabled={search.isPending}>
          Search
        </button>
      </form>
      {search.isError && <ErrorBox error={search.error} />}
      {search.data?.no_answer && <p className="muted">No passage is similar enough to answer this (below the no-answer threshold).</p>}
      {search.data?.chunks.map((c) => (
        <article key={c.chunk_id} className="card">
          <div className="row">
            <strong>{c.doc}</strong>
            <span className="muted">page {c.page}</span>
            <span className="badge">{words(c.doc_type)}</span>
            <span className="muted">similarity {c.score.toFixed(3)}</span>
            <code className="muted">
              {c.doc}:{c.page}:{c.chunk_id}
            </code>
          </div>
          <pre className="excerpt">{c.text}</pre>
        </article>
      ))}
    </div>
  );
}
