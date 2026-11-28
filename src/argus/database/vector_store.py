"""pgvector-backed ``VectorStore`` over the ``regulation_documents`` table."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from argus.database.orm import EMBED_DIM, RegulationDocumentRow
from argus.domain.models import Chunk, RetrievalResult
from argus.domain.ports import Embedder
from argus.rag.documents import source_for
from argus.rag.memory_store import result_from_scored


class PgVectorStore:
    """Cosine search with the pgvector ``<=>`` operator (HNSW index, ``vector_cosine_ops``)."""

    def __init__(self, factory: sessionmaker[Session], embedder: Embedder) -> None:
        if embedder.dim != EMBED_DIM:
            raise ValueError(f"embedder dim {embedder.dim} != column dim {EMBED_DIM}")
        self._factory = factory
        self._embedder = embedder

    def add(self, chunks: Sequence[Chunk]) -> int:
        """Embed and upsert chunks (re-indexing a document replaces its rows)."""
        if not chunks:
            return 0
        vecs = self._embedder.embed([c.text for c in chunks])
        rows = [
            {
                "document_id": c.chunk_id,
                "title": c.doc,
                "source": source_for(c.doc, c.doc_type),
                "doc_type": c.doc_type,
                "page": c.page,
                "chunk_text": c.text,
                "embedding": vec.tolist(),
            }
            for c, vec in zip(chunks, vecs, strict=True)
        ]
        stmt = insert(RegulationDocumentRow).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=[RegulationDocumentRow.document_id],
            set_={k: stmt.excluded[k] for k in rows[0] if k != "document_id"},
        )
        with self._factory.begin() as s:
            s.execute(stmt)
        return len(rows)

    def retrieve(
        self, query: str, k: int = 4, threshold: float = 0.3, doc_type: str | None = None
    ) -> RetrievalResult:
        """Top-``k`` chunks by cosine similarity (1 - cosine distance)."""
        qvec = self._embedder.embed_query(query)[0].tolist()
        distance = RegulationDocumentRow.embedding.cosine_distance(qvec)
        stmt = select(RegulationDocumentRow, distance.label("distance")).order_by(distance)
        if doc_type is not None:
            stmt = stmt.where(RegulationDocumentRow.doc_type == doc_type)
        with self._factory() as s:
            result = s.execute(stmt.limit(max(1, min(k, 50)))).all()
        scored = [
            (
                Chunk(
                    chunk_id=row.document_id,
                    doc=row.title,
                    page=row.page,
                    text=row.chunk_text,
                    doc_type=row.doc_type,  # CHECK constraint guarantees a valid value
                ),
                1.0 - float(dist),
            )
            for row, dist in result
        ]
        return result_from_scored(query, scored, threshold)

    def count(self) -> int:
        """Number of stored chunks."""
        with self._factory() as s:
            return int(s.scalar(select(func.count()).select_from(RegulationDocumentRow)) or 0)
