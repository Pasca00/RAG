"""Chunk -> load -> hybrid search against a real Postgres (pgvector) with a fake embedder.

Run with:  REZIAI_TEST_DATABASE_URL=postgresql+psycopg://reziai:reziai@localhost:5432/reziai_test
The database name must end in "_test": the fixture drops and recreates the content schema.
"""

import hashlib
import math
import os
import re
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, make_url, text

from reziai.inference.embeddings import EMBEDDING_DIM, EmbeddingError
from reziai.retrieval import Retriever, RerankError, SearchFilters
from reziai_ingest.chunk import chunk_document
from reziai_ingest.load import load_document
from reziai_ingest.models import ParsedDocument, TocEntry

DB_URL = os.environ.get("REZIAI_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DB_URL, reason="REZIAI_TEST_DATABASE_URL not set")
ALEMBIC_INI = Path(__file__).resolve().parents[2] / "backend" / "alembic.ini"


class FakeEmbedder:
    """Hashed bag-of-words vectors: texts sharing words end up close."""

    model = "fake-bow"

    def __init__(self) -> None:
        self.embedded: list[str] = []
        self.fail = False

    def embed(self, texts: list[str]) -> list[list[float]]:
        if self.fail:
            raise EmbeddingError("down")
        self.embedded += texts
        return [self._vector(t) for t in texts]

    @staticmethod
    def _vector(t: str) -> list[float]:
        v = [0.0] * EMBEDDING_DIM
        v[0] = 1e-3  # never the zero vector (cosine distance would be NaN)
        for word in re.findall(r"\w+", t.lower()):
            v[int(hashlib.md5(word.encode()).hexdigest(), 16) % EMBEDDING_DIM] += 1.0
        norm = math.sqrt(sum(x * x for x in v))
        return [x / norm for x in v]


class FakeReranker:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def rerank(self, query: str, texts: list[str]) -> list[float]:
        if self.fail:
            raise RerankError("down")
        return [float(len(t)) for t in texts]  # longest first: easy to assert


def _medicala(hta_text: str) -> ParsedDocument:
    return ParsedDocument(
        title="Manual de medicină internă",
        file_sha256="a" * 64,
        page_count=3,
        toc=[
            TocEntry(1, "Cardiologie", 1),
            TocEntry(2, "Insuficiența cardiacă", 2),
            TocEntry(2, "Hipertensiunea arterială", 3),
        ],
        pages=[
            "Cardiologie\n\nAparatul cardiovascular asigură perfuzia tisulară.",
            "Insuficiența cardiacă\n\nInsuficiența cardiacă este un sindrom clinic caracterizat "
            "prin dispnee, fatigabilitate și edeme. Tratamentul include inhibitori ai enzimei "
            "de conversie și betablocante.",
            f"Hipertensiunea arterială\n\n{hta_text}",
        ],
    )


CHIRURGIE = ParsedDocument(
    title="Manual de chirurgie",
    file_sha256="b" * 64,
    page_count=1,
    toc=[TocEntry(1, "Chirurgie digestivă", 1)],
    pages=["Chirurgie digestivă\n\nApendicita acută debutează cu durere în fosa iliacă dreaptă."],
)


@pytest.fixture(scope="module")
def engine():
    assert make_url(DB_URL).database.endswith("_test"), "refusing to wipe a non-test database"
    eng = create_engine(DB_URL)
    with eng.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS content CASCADE"))
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("sqlalchemy.url", DB_URL)
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
    yield eng
    eng.dispose()


@pytest.fixture(scope="module")
def embedder(engine):
    emb = FakeEmbedder()
    load_document(engine, chunk_document(_medicala("Valori tensionale peste 140/90 mmHg.")),
                  code="medicala", embedder=emb)
    load_document(engine, chunk_document(CHIRURGIE), code="chirurgie", embedder=emb)
    return emb


def test_keyword_side_ignores_diacritics_and_returns_citation_fields(engine, embedder):
    result = Retriever(engine, embedder).search("insuficienta cardiaca dispnee")
    assert result.mode == "hybrid"
    top = result.chunks[0]
    assert top.document_code == "medicala"
    assert top.document_title == "Manual de medicină internă"
    assert top.heading_path == ["Cardiologie", "Insuficiența cardiacă"]
    assert (top.page_start, top.page_end) == (2, 2)
    assert "dispnee" in top.text


def test_embedder_down_falls_back_to_keyword_only(engine, embedder):
    embedder.fail = True
    try:
        result = Retriever(engine, embedder).search("apendicita")
    finally:
        embedder.fail = False
    assert result.mode == "keyword_only"
    assert [c.document_code for c in result.chunks] == ["chirurgie"]


def test_filters_by_document_chapter_and_pages(engine, embedder):
    retriever = Retriever(engine, embedder)
    only_surgery = retriever.search("durere tratament", SearchFilters(documents=("chirurgie",)))
    assert only_surgery.chunks and {c.document_code for c in only_surgery.chunks} == {"chirurgie"}

    hta = retriever.search(
        "tratament", SearchFilters(chapter=("Cardiologie", "Hipertensiunea arterială"))
    )
    assert hta.chunks and all(c.heading_path[1] == "Hipertensiunea arterială" for c in hta.chunks)

    page3 = retriever.search("cardiologie", SearchFilters(documents=("medicala",), page_from=3))
    assert page3.chunks and all(c.page_end >= 3 for c in page3.chunks)


def test_reranker_reorders_and_failures_keep_rrf_order(engine, embedder):
    reranked = Retriever(engine, embedder, FakeReranker()).search("cardiaca tratament edeme")
    assert reranked.reranked
    lengths = [len(" > ".join(c.heading_path) + "\n" + c.text) for c in reranked.chunks]
    assert lengths == sorted(lengths, reverse=True)

    fallback = Retriever(engine, embedder, FakeReranker(fail=True)).search("cardiaca")
    assert not fallback.reranked and fallback.chunks


def test_reindex_activates_new_version_and_reuses_unchanged_embeddings(engine, embedder):
    embedder.embedded.clear()
    stats = load_document(engine, chunk_document(_medicala("Valori tensionale peste 130/80 mmHg.")),
                          code="medicala", embedder=embedder)

    assert stats.index_version == 2
    assert stats.embedded == 1 and len(embedder.embedded) == 1  # only the changed chunk
    assert "130/80" in embedder.embedded[0]

    texts = [c.text for c in Retriever(engine, embedder).search("valori tensionale mmHg").chunks]
    assert any("130/80" in t for t in texts)
    assert not any("140/90" in t for t in texts)
