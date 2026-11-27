import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { useAuth } from "../auth";
import { ErrorBox } from "../components/ui";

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
      <h1>Evidence Explorer</h1>
      <p className="muted">Semantic search (pgvector) over indexed regulations and internal policies — the same retrieval the agent uses.</p>
      <form className="row" onSubmit={submit} role="search">
        <input
          aria-label="Search query"
          placeholder="e.g. funnel account red flags"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          minLength={3}
          maxLength={500}
          style={{ flex: 1, minWidth: 280 }}
        />
        <select aria-label="Document type" value={docType} onChange={(e) => setDocType(e.target.value)}>
          <option value="">all documents</option>
          <option value="regulation">regulations</option>
          <option value="policy">internal policies</option>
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
            <span className="badge">{c.doc_type}</span>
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
