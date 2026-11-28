"""Embedders: BGE via sentence-transformers (default) and an offline hashing embedder."""

from __future__ import annotations

import re
import zlib
from itertools import pairwise

import numpy as np


class HashingEmbedder:
    """Deterministic bag-of-words (unigram + bigram) feature hashing. Offline; for tests."""

    def __init__(self, dim: int = 2048) -> None:
        self.dim = dim
        self.name = f"hashing-{dim}"

    def embed(self, texts: list[str]) -> np.ndarray:
        """Hash word unigrams and bigrams into a fixed-size normalised vector."""
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            words = re.findall(r"[a-z0-9]+", text.lower())
            for feat in words + [f"{a} {b}" for a, b in pairwise(words)]:
                h = zlib.crc32(feat.encode())
                out[row, h % self.dim] += 1.0 if (h >> 16) & 1 else -1.0
        norms = np.linalg.norm(out, axis=1, keepdims=True)
        return out / np.where(norms == 0, 1.0, norms)

    def embed_query(self, text: str) -> np.ndarray:
        """Queries and passages share one space."""
        return self.embed([text])


class SentenceTransformerEmbedder:
    """sentence-transformers model on CPU with normalised output.

    BGE v1.5 retrieval works best when short queries carry an instruction prefix while
    passages do not, so ``embed_query`` prepends ``query_instruction``.
    """

    def __init__(self, model_name: str, query_instruction: str = "") -> None:
        from sentence_transformers import SentenceTransformer

        self.name = model_name
        self._model = SentenceTransformer(model_name, device="cpu")
        self.dim = int(self._model.get_sentence_embedding_dimension() or 0)
        self._query_instruction = query_instruction

    def embed(self, texts: list[str]) -> np.ndarray:
        """Encode passages."""
        vecs = self._model.encode(texts, normalize_embeddings=True, convert_to_numpy=True)
        return np.asarray(vecs, dtype=np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        """Encode a search query with the model's query instruction."""
        return self.embed([self._query_instruction + text])
