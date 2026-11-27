"""Load regulation/policy documents, split them recursively, and fetch public sources."""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path

from langchain_text_splitters import RecursiveCharacterTextSplitter

from argus.domain.models import Chunk, DocType

Page = tuple[str, int, str]  # (doc, page number starting at 1, text)
SKIP_FILES = {"SOURCES.md", "README.md"}
logging.getLogger("pypdf").setLevel(logging.ERROR)  # font-encoding noise on FinCEN PDFs


def _clean(text: str) -> str:
    """Join hyphenated line breaks, keep paragraph breaks, collapse other whitespace."""
    text = re.sub(r"-\n(\w)", r"\1", text)
    paragraphs = re.split(r"\n\s*\n", text)
    return "\n\n".join(p for p in (re.sub(r"\s+", " ", p).strip() for p in paragraphs) if p)


def doc_name(path: Path) -> str:
    """File stem made safe for ``doc:page:chunk`` citations."""
    return re.sub(r"[^A-Za-z0-9_-]+", "_", path.stem)


def load_documents(directory: Path) -> list[Page]:
    """Load PDFs (one entry per page) and Markdown/text files (page 1) from ``directory``."""
    pages: list[Page] = []
    if not directory.exists():
        return pages
    for path in sorted(directory.iterdir()):
        if path.name in SKIP_FILES or path.suffix.lower() not in {".pdf", ".md", ".txt"}:
            continue
        if path.suffix.lower() == ".pdf":
            from pypdf import PdfReader

            for n, page in enumerate(PdfReader(path).pages, start=1):
                text = _clean(page.extract_text() or "")
                if text:
                    pages.append((doc_name(path), n, text))
        else:
            pages.append((doc_name(path), 1, _clean(path.read_text(encoding="utf-8"))))
    return pages


def chunk_id(doc: str, page: int, index: int) -> str:
    """Stable chunk id, so re-indexing a document yields the same citations."""
    return (
        "c" + hashlib.sha1(f"{doc}|{page}|{index}".encode(), usedforsecurity=False).hexdigest()[:8]
    )


def chunk_pages(
    pages: list[Page], chunk_chars: int, overlap: int, doc_type: DocType = "regulation"
) -> list[Chunk]:
    """Recursively split each page (paragraph -> line -> word) into <= ``chunk_chars`` pieces.

    Consecutive pieces share up to ``overlap`` characters. Chunks never cross pages, so every
    citation points at an exact page.
    """
    if not 0 <= overlap < chunk_chars:
        raise ValueError("overlap must be >= 0 and < chunk_chars")
    splitter = RecursiveCharacterTextSplitter(chunk_size=chunk_chars, chunk_overlap=overlap)
    chunks: list[Chunk] = []
    for doc, page, text in pages:
        for i, piece in enumerate(splitter.split_text(text)):
            chunks.append(
                Chunk(
                    chunk_id=chunk_id(doc, page, i),
                    doc=doc,
                    page=page,
                    text=piece,
                    doc_type=doc_type,
                )
            )
    return chunks


# Public documents for data/regulations/. FinCEN works are US-government (public domain) and
# are downloaded by `argus fetch-docs`. FATF content is "all rights reserved" and its site
# blocks scripted downloads, so it is optional and must be saved manually (see SOURCES.md).
DOC_SOURCES = {
    "fincen_ctr_reference_guide.pdf": (
        "https://www.fincen.gov/sites/default/files/shared/CTRPamphlet.pdf"
    ),
    "fincen_money_mule_advisory_2020.pdf": (
        "https://www.fincen.gov/sites/default/files/advisory/2020-07-07/"
        "Advisory_%20Imposter_and_Money_Mule_COVID_19_508_FINAL.pdf"
    ),
    "fincen_funnel_accounts_advisory_2014.pdf": (
        "https://www.fincen.gov/sites/default/files/advisory/FIN-2014-A005.pdf"
    ),
}


def fetch_documents(directory: Path) -> list[str]:
    """Download missing public documents into ``directory``; return the files fetched."""
    import httpx

    directory.mkdir(parents=True, exist_ok=True)
    fetched = []
    for name, url in DOC_SOURCES.items():
        target = directory / name
        if target.exists():
            continue
        resp = httpx.get(url, follow_redirects=True, timeout=60)
        resp.raise_for_status()
        if not resp.content.startswith(b"%PDF"):
            raise ValueError(f"{url} did not return a PDF")
        target.write_bytes(resp.content)
        fetched.append(name)
    return fetched


def source_for(doc: str, doc_type: str) -> str:
    """Public URL for a known regulation, else the repository path of the document."""
    for name, url in DOC_SOURCES.items():
        if doc_name(Path(name)) == doc:
            return url
    folder = "policies" if doc_type == "policy" else "regulations"
    return f"data/{folder}/{doc}"


def load_corpus(
    regulations_dir: Path, policies_dir: Path, chunk_chars: int, overlap: int
) -> list[Chunk]:
    """Chunks for every regulation and internal-policy document."""
    regs = chunk_pages(load_documents(regulations_dir), chunk_chars, overlap, "regulation")
    policies = chunk_pages(load_documents(policies_dir), chunk_chars, overlap, "policy")
    return regs + policies
