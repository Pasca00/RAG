"""Hybrid retrieval: dense (pgvector) + keyword (Postgres FTS), fused with Reciprocal Rank Fusion,
then optionally reranked by a cross-encoder.

Degrades instead of failing: embedder down -> keyword-only; reranker down -> RRF order.
"""

import logging
from dataclasses import dataclass, replace
from typing import Literal

from sqlalchemy import Engine, text

from reziai.content.normalize import normalize_query
from reziai.inference.embeddings import Embedder, EmbeddingError, to_pgvector
from reziai.retrieval.rerank import Reranker, RerankError

log = logging.getLogger(__name__)

Mode = Literal["hybrid", "keyword_only"]


@dataclass(frozen=True)
class SearchFilters:
    documents: tuple[str, ...] = ()  # source_document.code values
    chapter: tuple[str, ...] = ()  # heading-path prefix, outermost first
    page_from: int | None = None
    page_to: int | None = None


@dataclass(frozen=True)
class ScoredChunk:
    chunk_id: int
    document_code: str
    document_title: str
    heading_path: list[str]
    page_start: int
    page_end: int
    text: str
    score: float


@dataclass(frozen=True)
class SearchResult:
    chunks: list[ScoredChunk]
    mode: Mode
    reranked: bool


# shortcut: the dense branch scans every active chunk exactly (no HNSW index). That's a few ms
# for ~40k chunks; add an HNSW index + `hnsw.iterative_scan` if eval shows latency matters.
_HYBRID_SQL = text(
    """
WITH active AS (
    SELECT c.id, c.content_hash, c.tsv
    FROM content.chunk c
    JOIN content.active_index ai
      ON ai.document_id = c.document_id AND ai.index_version = c.index_version
    JOIN content.source_document d ON d.id = c.document_id
    WHERE (CAST(:documents AS text[]) IS NULL OR d.code = ANY(CAST(:documents AS text[])))
      AND (CAST(:chapter AS text[]) IS NULL
           OR c.heading_path[1:cardinality(CAST(:chapter AS text[]))] = CAST(:chapter AS text[]))
      AND (CAST(:page_from AS int) IS NULL OR c.page_end >= CAST(:page_from AS int))
      AND (CAST(:page_to AS int) IS NULL OR c.page_start <= CAST(:page_to AS int))
),
dense AS (
    SELECT a.id, row_number() OVER (ORDER BY e.embedding <=> CAST(:embedding AS vector)) AS r
    FROM active a
    JOIN content.chunk_embedding e ON e.content_hash = a.content_hash AND e.model = :model
    WHERE CAST(:embedding AS vector) IS NOT NULL
    ORDER BY e.embedding <=> CAST(:embedding AS vector)
    LIMIT :k
),
lex AS (
    SELECT a.id, row_number() OVER (ORDER BY ts_rank_cd(a.tsv, q) DESC) AS r
    FROM active a, websearch_to_tsquery('content.ro_unaccent', :query) q
    WHERE a.tsv @@ q
    ORDER BY ts_rank_cd(a.tsv, q) DESC
    LIMIT :k
),
fused AS (
    SELECT id, sum(1.0 / (:rrf_k + r)) AS score
    FROM (SELECT id, r FROM dense UNION ALL SELECT id, r FROM lex) u
    GROUP BY id
)
SELECT f.id, f.score, c.body, c.heading_path, c.page_start, c.page_end,
       d.code AS document_code, d.title AS document_title
FROM fused f
JOIN content.chunk c ON c.id = f.id
JOIN content.source_document d ON d.id = c.document_id
ORDER BY f.score DESC, f.id
LIMIT :k
"""
)


class Retriever:
    def __init__(
        self,
        engine: Engine,
        embedder: Embedder,
        reranker: Reranker | None = None,
        *,
        candidates: int = 50,
        rerank_top: int = 30,
        rrf_k: int = 60,
    ) -> None:
        self._engine = engine
        self._embedder = embedder
        self._reranker = reranker
        self._candidates = candidates
        self._rerank_top = rerank_top
        self._rrf_k = rrf_k

    def search(
        self, query: str, filters: SearchFilters = SearchFilters(), limit: int = 8
    ) -> SearchResult:
        q = normalize_query(query)
        if not q:
            raise ValueError("empty query")

        mode: Mode = "hybrid"
        embedding: str | None
        try:
            embedding = to_pgvector(self._embedder.embed([q])[0])
        except EmbeddingError:
            log.warning("embedder unavailable; falling back to keyword-only search", exc_info=True)
            embedding, mode = None, "keyword_only"

        params = {
            "query": q,
            "embedding": embedding,
            "model": self._embedder.model,
            "documents": list(filters.documents) or None,
            "chapter": [normalize_query(t) for t in filters.chapter] or None,
            "page_from": filters.page_from,
            "page_to": filters.page_to,
            "k": max(self._candidates, limit),
            "rrf_k": self._rrf_k,
        }
        with self._engine.connect() as conn:
            rows = conn.execute(_HYBRID_SQL, params).mappings().all()
        hits = [
            ScoredChunk(
                chunk_id=r["id"],
                document_code=r["document_code"],
                document_title=r["document_title"],
                heading_path=list(r["heading_path"]),
                page_start=r["page_start"],
                page_end=r["page_end"],
                text=r["body"],
                score=float(r["score"]),
            )
            for r in rows
        ]

        reranked = False
        if self._reranker is not None and len(hits) > 1:
            head = hits[: self._rerank_top]
            try:
                scores = self._reranker.rerank(
                    q, [" > ".join(h.heading_path) + "\n" + h.text for h in head]
                )
            except RerankError:
                log.warning("reranker unavailable; keeping RRF order", exc_info=True)
            else:
                hits = sorted(
                    (replace(h, score=s) for h, s in zip(head, scores, strict=True)),
                    key=lambda h: h.score,
                    reverse=True,
                )
                reranked = True
        return SearchResult(chunks=hits[:limit], mode=mode, reranked=reranked)
