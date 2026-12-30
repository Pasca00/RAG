"""Cross-encoder reranking via Hugging Face Text Embeddings Inference (TEI) /rerank.

Use a multilingual model (BAAI/bge-reranker-v2-m3); the base/large BGE rerankers are EN/ZH only.
"""

from typing import Protocol

import httpx


class RerankError(RuntimeError):
    pass


class Reranker(Protocol):
    def rerank(self, query: str, texts: list[str]) -> list[float]:
        """Return one relevance score per text, in input order."""
        ...


class TeiReranker:
    def __init__(
        self, base_url: str, *, timeout: float = 10.0, client: httpx.Client | None = None
    ) -> None:
        self._url = base_url.rstrip("/") + "/rerank"
        self._client = client or httpx.Client(timeout=timeout)

    def rerank(self, query: str, texts: list[str]) -> list[float]:
        if not texts:
            return []
        try:
            response = self._client.post(
                self._url, json={"query": query, "texts": texts, "truncate": True}
            )
            response.raise_for_status()
            scores = {int(item["index"]): float(item["score"]) for item in response.json()}
            return [scores[i] for i in range(len(texts))]
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            raise RerankError(f"rerank request to {self._url} failed: {exc}") from exc
