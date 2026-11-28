"""RAG tests (T13-T16, T43). Use the offline HashingEmbedder: no model download, no network."""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path

import pytest

from argus.config import Settings
from argus.domain.models import Chunk
from argus.rag.documents import chunk_pages, load_corpus, load_documents, source_for
from argus.rag.embedders import HashingEmbedder
from argus.rag.memory_store import InMemoryVectorStore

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
POLICIES = Path(__file__).resolve().parents[1] / "data" / "policies"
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


def _store(chunks: list[Chunk]) -> InMemoryVectorStore:
    store = InMemoryVectorStore(HashingEmbedder())
    store.add(chunks)
    return store


def test_t13_chunk_sizes_and_overlap() -> None:
    """T13: recursive chunks never exceed the size bound and consecutive chunks overlap."""
    paragraphs = [" ".join(f"w{p}x{i}" for i in range(200)) for p in range(4)]
    text = "\n\n".join(paragraphs)
    chunks = chunk_pages([("doc", 1, text)], chunk_chars=500, overlap=100)
    sizes = [len(c.text) for c in chunks]
    assert len(chunks) >= 5
    assert all(s <= 500 for s in sizes) and all(s >= 50 for s in sizes)
    shared = [set(a.text.split()) & set(b.text.split()) for a, b in pairwise(chunks)]
    assert sum(1 for x in shared if x) >= len(chunks) // 2  # overlap within paragraphs
    with pytest.raises(ValueError):
        chunk_pages([("doc", 1, text)], chunk_chars=50, overlap=50)


def test_t14_chunks_have_metadata(reg_dir: Path) -> None:
    """T14: every chunk has doc/page/chunk_id/doc_type; ids are stable; SOURCES.md skipped."""
    pages = load_documents(reg_dir)
    assert {p[0] for p in pages} == {"structuring_guide", "mule_advisory"}
    chunks = chunk_pages(pages, chunk_chars=1200, overlap=200, doc_type="policy")
    assert chunks
    for c in chunks:
        assert c.doc and c.page >= 1 and c.chunk_id and c.text and c.doc_type == "policy"
        assert c.citation == f"{c.doc}:{c.page}:{c.chunk_id}"
    assert len({c.chunk_id for c in chunks}) == len(chunks)
    again = chunk_pages(load_documents(reg_dir), chunk_chars=1200, overlap=200)
    assert [c.chunk_id for c in again] == [c.chunk_id for c in chunks]


def test_t15_retrieve_known_phrase(reg_dir: Path) -> None:
    """T15: a known phrase retrieves its source chunk in the top 3; doc_type filters apply."""
    regs = chunk_pages(load_documents(reg_dir), chunk_chars=1200, overlap=200)
    policy = Chunk(chunk_id="cpol0001", doc="policy", page=1, text=MULES, doc_type="policy")
    store = _store([*regs, policy])
    query = "many incoming transfers from unrelated senders then wires the funds out"
    res = store.retrieve(query, k=3, threshold=0.1)
    assert not res.no_answer
    assert "mule_advisory" in [c.doc for c in res.chunks[:3]]
    assert res.chunks == sorted(res.chunks, key=lambda c: -c.score)
    only_policy = store.retrieve(query, k=3, threshold=0.1, doc_type="policy")
    assert [c.chunk_id for c in only_policy.chunks] == ["cpol0001"]
    assert store.add([policy]) == 1 and store.count() == len(regs) + 1  # upsert, no duplicate


def test_t16_irrelevant_query_no_answer(reg_dir: Path) -> None:
    """T16: an irrelevant query ('pizza recipe') returns no_answer=True."""
    store = _store(chunk_pages(load_documents(reg_dir), chunk_chars=1200, overlap=200))
    assert store.retrieve("pizza recipe", k=4, threshold=0.1).no_answer is True
    assert store.retrieve("anything", doc_type="policy").no_answer is True


def test_t43_sample_policy_is_indexed_as_policy(settings: Settings) -> None:
    """T43: the committed sample internal policy loads as doc_type=policy and answers a
    policy question; SOURCES.md is never indexed."""
    chunks = load_corpus(
        settings.regulations_dir, POLICIES, settings.chunk_chars, settings.chunk_overlap_chars
    )
    assert chunks and {c.doc_type for c in chunks} == {"policy"}
    assert all(len(c.text) <= settings.chunk_chars for c in chunks)
    store = _store(chunks)
    res = store.retrieve("how many distinct senders within seven days", k=3, threshold=0.1)
    assert not res.no_answer and "Ten or more distinct senders" in res.chunks[0].text
    assert source_for(res.chunks[0].doc, "policy") == f"data/policies/{res.chunks[0].doc}"
