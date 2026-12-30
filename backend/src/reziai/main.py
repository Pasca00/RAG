"""ReziAI API. For now: health checks and LLM-free bibliography search.

shortcut: /api/v1/search has no auth yet (identity module is not built); keep it off the tunnel.
"""

from functools import lru_cache
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import Engine, create_engine, text

from reziai.inference.embeddings import OpenAIEmbedder
from reziai.retrieval import Retriever, SearchFilters, TeiReranker
from reziai.settings import load_settings

SNIPPET_CHARS = 300  # copyright: the API never returns whole textbook passages

app = FastAPI(title="ReziAI API", version="0.1.0")


@lru_cache
def get_engine() -> Engine:
    return create_engine(load_settings().database_url, pool_pre_ping=True)


@lru_cache
def get_retriever() -> Retriever:
    s = load_settings()
    reranker = TeiReranker(s.reranker_url) if s.reranker_url else None
    embedder = OpenAIEmbedder(s.embeddings_base_url, s.embedding_model, timeout=10.0)
    return Retriever(get_engine(), embedder, reranker)


class SearchHit(BaseModel):
    chunk_id: int
    document_code: str
    document_title: str
    heading_path: list[str]
    page_start: int
    page_end: int
    snippet: str
    score: float


class SearchResponse(BaseModel):
    mode: Literal["hybrid", "keyword_only"]
    reranked: bool
    hits: list[SearchHit]


def make_snippet(passage: str, limit: int = SNIPPET_CHARS) -> str:
    passage = " ".join(passage.split())
    if len(passage) <= limit:
        return passage
    cut = passage.rfind(" ", 0, limit)
    return passage[: cut if cut > 0 else limit] + "…"


@app.get("/health/live")
def live() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready")
def ready(engine: Annotated[Engine, Depends(get_engine)]) -> dict[str, str]:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ok"}


@app.get("/api/v1/search", response_model=SearchResponse)
def search(
    q: Annotated[str, Query(min_length=2, max_length=500)],
    retriever: Annotated[Retriever, Depends(get_retriever)],
    document: Annotated[list[str] | None, Query(description="Document codes")] = None,
    chapter: Annotated[
        list[str] | None, Query(description="Heading-path prefix, outermost first")
    ] = None,
    page_from: Annotated[int | None, Query(ge=1)] = None,
    page_to: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 8,
) -> SearchResponse:
    if not q.strip():
        raise HTTPException(status_code=422, detail="empty query")
    filters = SearchFilters(
        documents=tuple(document or ()),
        chapter=tuple(chapter or ()),
        page_from=page_from,
        page_to=page_to,
    )
    result = retriever.search(q, filters, limit=limit)
    return SearchResponse(
        mode=result.mode,
        reranked=result.reranked,
        hits=[
            SearchHit(
                chunk_id=c.chunk_id,
                document_code=c.document_code,
                document_title=c.document_title,
                heading_path=c.heading_path,
                page_start=c.page_start,
                page_end=c.page_end,
                snippet=make_snippet(c.text),
                score=c.score,
            )
            for c in result.chunks
        ],
    )
