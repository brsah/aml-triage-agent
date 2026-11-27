"""In-process vector store (exact cosine search with numpy). For tests and offline runs;
PostgreSQL deployments use ``argus.database.vector_store.PgVectorStore``."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from argus.domain.models import Chunk, RetrievalResult, RetrievedChunk
from argus.domain.ports import Embedder


def result_from_scored(
    query: str, scored: list[tuple[Chunk, float]], threshold: float
) -> RetrievalResult:
    """Build a RetrievalResult from (chunk, cosine score) pairs sorted best-first."""
    found = [
        RetrievedChunk(**c.model_dump(exclude={"score"}), score=round(s, 4)) for c, s in scored
    ]
    no_answer = not found or found[0].score < threshold
    return RetrievalResult(query=query, chunks=found, no_answer=no_answer)


class InMemoryVectorStore:
    """Exact inner-product search over L2-normalised embeddings (= cosine similarity)."""

    def __init__(self, embedder: Embedder) -> None:
        self._embedder = embedder
        self.chunks: list[Chunk] = []
        self._vecs = np.zeros((0, embedder.dim), dtype=np.float32)

    def add(self, chunks: Sequence[Chunk]) -> int:
        """Embed and append chunks (a chunk id already present is replaced)."""
        if not chunks:
            return 0
        new_ids = {c.chunk_id for c in chunks}
        keep = [i for i, c in enumerate(self.chunks) if c.chunk_id not in new_ids]
        vecs = self._embedder.embed([c.text for c in chunks])
        self.chunks = [self.chunks[i] for i in keep] + list(chunks)
        self._vecs = np.vstack([self._vecs[keep], vecs])
        return len(chunks)

    def retrieve(
        self, query: str, k: int = 4, threshold: float = 0.3, doc_type: str | None = None
    ) -> RetrievalResult:
        """Top-``k`` chunks by cosine score, optionally restricted to one ``doc_type``."""
        idx = [i for i, c in enumerate(self.chunks) if doc_type in (None, c.doc_type)]
        if not idx:
            return RetrievalResult(query=query, chunks=[], no_answer=True)
        scores = self._vecs[idx] @ self._embedder.embed_query(query)[0]
        order = np.argsort(-scores, kind="stable")[: max(1, k)]
        scored = [(self.chunks[idx[int(j)]], float(scores[int(j)])) for j in order]
        return result_from_scored(query, scored, threshold)

    def count(self) -> int:
        """Number of stored chunks."""
        return len(self.chunks)
