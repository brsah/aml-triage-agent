"""RAG tests (T13-T16). Use the offline HashingEmbedder: no model download, no network."""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path

import pytest

from aml_agent.rag import HashingEmbedder, RagIndex, chunk_pages, load_documents

STRUCTURING = (
    "Structuring is the practice of breaking up cash transactions into smaller amounts "
    "below the currency transaction report threshold of 10,000 dollars in order to evade "
    "reporting requirements. Financial institutions should file a suspicious activity report "
    "when a customer makes repeated cash deposits just under the threshold."
)
MULES = (
    "A money mule is a person who transfers illegally acquired money on behalf of others. "
    "Red flags include an account that receives many incoming transfers from unrelated senders "
    "and quickly wires the funds out to other accounts, keeping a small commission."
)
FILLER = " ".join(f"word{i}" for i in range(700))


@pytest.fixture
def reg_dir(tmp_path: Path) -> Path:
    """Two small regulation documents in Markdown."""
    d = tmp_path / "regulations"
    d.mkdir()
    (d / "structuring_guide.md").write_text(f"# Guide\n\n{STRUCTURING}\n\n{FILLER}\n")
    (d / "mule_advisory.md").write_text(f"# Advisory\n\n{MULES}\n")
    (d / "SOURCES.md").write_text("not a regulation; must be skipped")
    return d


def test_t13_chunk_sizes_and_overlap() -> None:
    """T13: chunks never exceed the size bound and consecutive chunks overlap."""
    pages = [("doc", 1, " ".join(f"w{i}" for i in range(1000)))]
    chunks = chunk_pages(pages, chunk_words=200, overlap=40)
    sizes = [len(c.text.split()) for c in chunks]
    assert len(chunks) >= 5
    assert all(s <= 200 for s in sizes) and all(s >= 40 for s in sizes)
    assert all(s == 200 for s in sizes[:-1])
    for a, b in pairwise(chunks):
        assert a.text.split()[-40:] == b.text.split()[:40]
    with pytest.raises(ValueError):
        chunk_pages(pages, chunk_words=50, overlap=50)


def test_t14_chunks_have_metadata(reg_dir: Path) -> None:
    """T14: every chunk has doc/page/chunk_id; SOURCES.md is not indexed."""
    pages = load_documents(reg_dir)
    assert {p[0] for p in pages} == {"structuring_guide", "mule_advisory"}
    chunks = chunk_pages(pages, chunk_words=200, overlap=40)
    assert chunks
    for c in chunks:
        assert c.doc and c.page >= 1 and c.chunk_id and c.text
        assert c.citation == f"{c.doc}:{c.page}:{c.chunk_id}"
    assert len({c.chunk_id for c in chunks}) == len(chunks)


def test_t15_retrieve_known_phrase(reg_dir: Path, tmp_path: Path) -> None:
    """T15: a known phrase retrieves its source chunk in the top 3 (also after save/load)."""
    emb = HashingEmbedder()
    chunks = chunk_pages(load_documents(reg_dir), chunk_words=200, overlap=40)
    index = RagIndex.build(chunks, emb)
    query = "many incoming transfers from unrelated senders then wires the funds out"
    res = index.retrieve(query, k=3, threshold=0.1)
    assert not res.no_answer
    assert "mule_advisory" in [c.doc for c in res.chunks[:3]]
    assert res.chunks == sorted(res.chunks, key=lambda c: -c.score)

    index.save(tmp_path / "idx")
    loaded = RagIndex.load(tmp_path / "idx", emb)
    assert loaded.retrieve(query, k=3, threshold=0.1).chunks[0].chunk_id == res.chunks[0].chunk_id


def test_t16_irrelevant_query_no_answer(reg_dir: Path) -> None:
    """T16: an irrelevant query ('pizza recipe') returns no_answer=True."""
    chunks = chunk_pages(load_documents(reg_dir), chunk_words=200, overlap=40)
    index = RagIndex.build(chunks, HashingEmbedder())
    assert index.retrieve("pizza recipe", k=4, threshold=0.1).no_answer is True
