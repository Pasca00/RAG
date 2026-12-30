# ReziAI

Architecture: [ReziAI-Architecture.md](ReziAI-Architecture.md). Implemented so far: the **RAG
retrieval milestone (M1)**, which covers textbook ingestion, hybrid search and `/api/v1/search`.

```
backend/    package `reziai`: normalization, embedding client, retriever, API, Alembic migrations
ingestion/  package `reziai_ingest`: parse (PyMuPDF) -> chunk -> embed + load
infra/compose/docker-compose.yml   Postgres + pgvector (and optional Ollama)
```

## Run it

```powershell
# 1. Services
docker compose -f infra/compose/docker-compose.yml up -d
ollama pull bge-m3

# 2. Python env (uv: `uv sync`; or plain pip)
python -m venv .venv; .venv\Scripts\pip install -e backend -e ingestion pytest

# 3. Schema
cd backend; ..\.venv\Scripts\alembic upgrade head; cd ..

# 4. Ingest one book (artifacts go to data/artifacts/<code>/)
.venv\Scripts\python -m reziai_ingest --code harrison --pdf data\pdfs\harrison.pdf --title "Harrison"
#    re-chunk without re-parsing:   --from-stage chunk
#    parse/chunk only (no DB):      --to-stage chunk

# 5. Search
.venv\Scripts\uvicorn reziai.main:app --reload
# http://localhost:8000/api/v1/search?q=insuficienta%20cardiaca&document=harrison
```

Configuration (env vars): `REZIAI_DATABASE_URL`, `REZIAI_EMBEDDINGS_BASE_URL` (default
`http://localhost:11434/v1`), `REZIAI_EMBEDDING_MODEL` (default `bge-m3`), and optionally
`REZIAI_RERANKER_URL` (a TEI server running `BAAI/bge-reranker-v2-m3`).

## Tests

```powershell
.venv\Scripts\pytest                                   # unit tests, no services needed
$env:REZIAI_TEST_DATABASE_URL = "postgresql+psycopg://reziai:reziai@localhost:5432/reziai_test"
.venv\Scripts\pytest ingestion/tests/test_db_end_to_end.py   # needs the compose Postgres
```

On Windows, keep the checkout (or at least the venv) on a short path. Deep paths exceed the
260-character limit and break compiled wheels such as SQLAlchemy's (`DLL load failed`).

## How it behaves

- **Hybrid search:** dense (bge-m3, pgvector cosine) and Postgres full-text (Romanian stemming +
  `unaccent`, so `insuficienta` finds `insuficiența`) are fused with RRF (k = 60), then reranked
  if a reranker is configured.
- **Degradation:** if the embedder is down, search runs keyword-only (`mode: "keyword_only"`). If
  the reranker is down, the RRF order is kept.
- **Citations:** each hit carries the book, heading path (chapter > section), page range, and a
  snippet capped at 300 characters.
- **Incremental re-index:** embeddings are keyed by content hash, so re-running only embeds chunks
  whose text or heading changed. Each run writes a new index version and switches to it
  atomically, and the previous version stays until it's cleaned up.
