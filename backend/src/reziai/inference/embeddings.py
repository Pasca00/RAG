"""Embedding client for any OpenAI-compatible /embeddings endpoint (Ollama, vLLM, TEI, llama.cpp).

Ingestion and query-time retrieval must call the same endpoint and model, or vectors won't match.
"""

from collections.abc import Sequence
from typing import Protocol

import httpx

EMBEDDING_DIM = 1024  # bge-m3; must match content.chunk_embedding.embedding vector(1024)


class EmbeddingError(RuntimeError):
    pass


class Embedder(Protocol):
    model: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class OpenAIEmbedder:
    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        timeout: float = 120.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.model = model
        self._url = base_url.rstrip("/") + "/embeddings"
        self._client = client or httpx.Client(timeout=timeout)

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            response = self._client.post(self._url, json={"model": self.model, "input": texts})
            response.raise_for_status()
            data = sorted(response.json()["data"], key=lambda d: d["index"])
            vectors = [d["embedding"] for d in data]
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            raise EmbeddingError(f"embedding request to {self._url} failed: {exc}") from exc
        if len(vectors) != len(texts) or any(len(v) != EMBEDDING_DIM for v in vectors):
            raise EmbeddingError(
                f"expected {len(texts)} vectors of dim {EMBEDDING_DIM} from model {self.model!r}"
            )
        return vectors


def to_pgvector(vector: Sequence[float]) -> str:
    """pgvector text literal; bind it with CAST(:param AS vector)."""
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"
