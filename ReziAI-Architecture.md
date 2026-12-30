# ReziAI: Architecture Proposal

**Status:** Draft v2 (all-Python backend) · **Date:** 2026-11-27 · **Audience:** one experienced engineer working on it part-time

---

## 0. Executive summary

ReziAI is a **modular monolith** (Python 3.13, FastAPI) with **one PostgreSQL database** (relational data, pgvector, full-text search and the job queue all live there). The whole backend is one Python codebase (a `uv` workspace) that runs as two processes, `api` and `worker`, and shares packages with the ingestion pipeline and the eval harness. Around it sit three things:

- an **offline ingestion pipeline** (same workspace, separate heavy image) that turns the three textbooks into structured, embedded chunks,
- a **local inference server** (Ollama at first, vLLM later if it's worth it) behind an OpenAI-compatible API,
- **one Expo (React Native) codebase** that builds for web, Android and iOS.

The most important design rule is the **one-way dependency on AI**. Quizzes, exams, flashcards, spaced repetition, adaptive selection, analytics and keyword search never call an LLM at request time. LLMs only do two things: answer tutor questions, and generate content in the background, where it is validated before it reaches the question bank. If the GPU goes down, the product loses its chat feature but stays usable.

Where I disagree with the stated preferences (details in §15):

| Preference | Verdict |
|---|---|
| Java / Spring Boot backend | **Replaced by Python (FastAPI).** One language across API, worker, ingestion and eval. The eval harness imports the production retriever directly. The cost is weaker compile-time guarantees, so mitigate with Pydantic everywhere, `pyright --strict`, and `import-linter` for module boundaries. |
| LangChain / LlamaIndex | **No.** Use a thin gateway of your own over the `openai` SDK + Pydantic. The frameworks add abstraction churn and hide exactly the parts you want to learn. Pydantic AI is optional, for the agent module only. Hybrid search is hand-written SQL, not a framework vector store. |
| vLLM | **Not at the start.** Ollama is simpler, falls back to CPU and is fine for 1–20 users. Code against the OpenAI-compatible API so you can switch later by changing config. |
| Next.js | **No.** The app sits behind a login, so SEO and SSR bring nothing. Expo Router covers web. |
| BGE-M3 sparse vectors for hybrid search | **No, not initially.** PostgreSQL full-text search with the `romanian` config plus `unaccent` gives you the keyword half with nothing new to run. |
| Terraform | **Only for Cloudflare** (tunnel, DNS, Access). Use a bootstrap script for the home server. |
| Redis / Kafka / K8s / Celery | **None of them.** `cachetools`, the `limits` library and Postgres (`SKIP LOCKED` + `LISTEN/NOTIFY`) cover caching, rate limiting and queueing for one node. |
| Keycloak | **Not initially.** Use minimal auth of your own (argon2 + opaque tokens) behind an interface, and move to OIDC when the app goes public. |
| Full OTel tracing stack | **Later.** Start with `prometheus_client` metrics, `structlog` JSON logs and per-request timing columns. Add Tempo when you want to study traces (Python OTel auto-instrumentation makes that cheap). |

---

## 1. Assumptions (stated, not invented)

| # | Assumption | If wrong… |
|---|---|---|
| A1 | The textbooks are **Romanian**, **text-based PDFs** (not scans), ~3,000–5,000 pages in total. | Scans need an OCR stage (Docling + Tesseract `ron`). Budget 2–3× the ingestion time. |
| A2 | Home server: Ubuntu, 8+ cores, 32 GB RAM, **one consumer NVIDIA GPU with 12–24 GB VRAM**. | CPU-only works for search, quizzes and background generation. Chat will feel slow (~3–8 tok/s on 7–8B Q4). |
| A3 | Exam format (verify against the current official methodology): **200 questions, 50 single-answer (CS, 4 pts) + 150 multiple-answer (CM, 5 options, 2–4 correct, 1 pt per correctly marked/unmarked option, 0 if fewer than 2 or more than 4 are marked), max 950 pts, ~4 h.** | Scoring and the blueprint are configuration plus a strategy class, so a change costs nothing structurally. |
| A4 | You legally own the PDFs. **Public distribution of verbatim content is a copyright question** (see §12.6). | It doesn't change the architecture, but it caps citation snippet length and forbids serving the PDFs. |
| A5 | Load: 1 user now; later ≤ a few hundred registered and ≤ 20 concurrent. | Beyond that, see the scaling notes. The monolith plus a separate inference box will go far. |
| A6 | Questions are **5-option**, matching the exam. | The schema allows N options anyway. |
| A7 | The app's UI and answers are in Romanian. | Prompts are templated per locale. |

---

## 2. System context

```mermaid
flowchart LR
    student(["Student<br/>web / Android / iOS"])
    admin(["You: admin + reviewer"])
    subgraph home["Home server (Docker Compose)"]
        reziai["ReziAI platform"]
    end
    cf["Cloudflare<br/>Tunnel + Access + DNS + TLS"]
    pdfs[("Official textbooks<br/>PDF, local disk")]
    backup[("Off-site backup<br/>B2 / external disk")]
    stores["App Store / Play Store<br/>(Expo EAS builds)"]
    gh["GitHub<br/>repo, Actions, GHCR"]

    student -- HTTPS --> cf
    admin -- HTTPS --> cf
    cf -- outbound-only tunnel --> reziai
    pdfs -- ingestion batch --> reziai
    reziai -- encrypted nightly backup --> backup
    gh -- images --> reziai
    gh -- builds --> stores
    stores --> student
```

Nothing calls an external AI API. The home server has **no inbound ports open**.

---

## 3. High-level component architecture

```mermaid
flowchart TB
    subgraph clients["Clients: one Expo codebase"]
        web["Web: react-native-web"]
        ios["iOS"]
        android["Android"]
    end

    subgraph edge["Edge"]
        cfd["cloudflared"]
        caddy["Caddy<br/>static web + reverse proxy + headers"]
    end

    subgraph api["ReziAI backend: FastAPI modular monolith<br/>one codebase, two processes: api + worker"]
        direction TB
        core["Core learning modules<br/>assessment · learning · flashcards · analytics · questionbank<br/>LLM-free"]
        ai["AI modules<br/>tutor · agent · generation"]
        retr["retrieval<br/>hybrid search, rerank"]
        gw["inference gateway<br/>quotas · concurrency · kill switch · circuit breaker"]
        jobs["worker process<br/>Postgres SKIP LOCKED + LISTEN/NOTIFY"]
    end

    subgraph data["Data"]
        pg[("PostgreSQL 17/18<br/>+ pgvector + FTS + ltree")]
    end

    subgraph inference["Inference: GPU"]
        ollama["Ollama<br/>chat LLM + bge-m3 embeddings"]
        tei["TEI: bge-reranker-v2-m3<br/>added in M2"]
    end

    subgraph offline["Offline / batch"]
        ingest["Python ingestion<br/>Docling + PyMuPDF"]
        eval["Python eval harness"]
    end

    clients --> cfd --> caddy --> api
    core --> pg
    ai --> retr --> pg
    ai --> gw --> ollama
    retr --> gw
    retr --> tei
    jobs --> pg
    ingest --> pg
    ingest --> ollama
    eval --> api
    eval --> pg
    eval --> ollama
```

**The key boundary:** `core` never imports `ai` or `gw`. An `import-linter` contract in CI enforces this.

---

## 4. Backend module decomposition

### 4.1 Platform choices

- **Python 3.13, FastAPI, Pydantic v2, uvicorn, fully `async`.** The workload is I/O-bound (Postgres, LLM HTTP calls, SSE streams), so one async process handles it comfortably. Stream SSE with `StreamingResponse` (or `sse-starlette`). Anything CPU-bound goes through `run_in_threadpool` so it never blocks the event loop. In practice nothing is, because embeddings and reranking are remote calls.
- **Why FastAPI and not Django:** Django gives you an admin site, auth and an ORM for free, and its admin could even host the review UI. But the API is Pydantic-schema-first, async streaming is central, and the review UI lives in the Expo app anyway. FastAPI + Pydantic generates the OpenAPI spec straight from the same models you validate with, so you maintain one source of truth.
- **SQLAlchemy 2.0 (async) + psycopg 3 + `pgvector` (python package).** Use the ORM for CRUD. Use `text()` / Core for retrieval and analytics SQL, which stays hand-written.
- **Alembic** owns every schema, including the `content` schema the ingestion pipeline writes into.
- **Module boundaries:** one top-level package per module (`reziai.assessment`, `reziai.learning`, …). Each exposes a `service.py` / `api.py` and keeps the rest private by convention. **`import-linter` contracts** run in CI: core modules may not import `reziai.inference`, and modules import each other only through their public module.
- **Domain events, without a broker:** a small in-process dispatcher. Handlers registered for `AnswerSubmitted` run **inside the same DB transaction** (cheap projections like mastery updates), so state can never diverge. Handlers that are slow or that need the LLM **insert a row into the `job` table in that same transaction** (a transactional outbox for free). Because the projections can be rebuilt from the answer log, you never depend on the dispatcher for correctness.
- **OpenAPI:** FastAPI generates it natively. CI exports `openapi.json`, which the TypeScript client is generated from.
- **Typing and quality:** `pyright` in strict mode, `ruff`, and Pydantic models at every boundary (HTTP, DB rows that leave a module, LLM output, job payloads).

### 4.2 Process model

| Process | Command | Does | Count |
|---|---|---|---|
| `api` | `uvicorn reziai.main:app --workers 1` | HTTP, SSE, interactive LLM calls | **1 process.** In-memory rate limits, LLM slot semaphores and caches are only global when there's one process. To scale out, move these into Postgres first (see §15 D15) |
| `worker` | `python -m reziai.worker` | Job loop: generation, auto-submit at exam deadline, materialized-view refresh, retention cleanup | 1 process, with per-job-type concurrency via `asyncio` tasks |
| `migrate` | `alembic upgrade head` | One-off before each deploy | — |

Both processes come from the **same image**. The LLM slot budget is split between them: `api` gets the interactive slots, `worker` the background slot. The worker additionally yields whenever `api` reports recent interactive load (a `system_setting.last_interactive_at` heartbeat written at most every 5 s), so background generation can't slow chat down.

### 4.3 Modules

```mermaid
flowchart LR
    identity
    content
    retrieval --> content
    retrieval --> inference
    inference
    tutor --> retrieval
    tutor --> inference
    questionbank --> content
    generation --> questionbank
    generation --> retrieval
    generation --> inference
    generation --> jobs
    assessment --> questionbank
    learning -.events.-> assessment
    learning -.events.-> flashcards
    flashcards --> content
    analytics --> learning
    analytics --> assessment
    agent --> learning
    agent --> assessment
    agent --> retrieval
    agent --> inference
    admin --> questionbank
    admin --> generation
    admin --> inference

    classDef nollm fill:#d6f5d6,stroke:#2a7
    class identity,content,questionbank,assessment,learning,flashcards,analytics nollm
```

Green modules never depend on `inference`. Dotted arrows are events, not calls: `learning` **listens to** `AnswerSubmitted`, `ExamSubmitted` and `FlashcardReviewed`, so assessment doesn't know learning exists.

| Module | Responsibilities | Public interface (Python API / REST) | Depends on | Failure modes | Scaling notes |
|---|---|---|---|---|---|
| **identity** | Users, credentials, tokens, roles (USER, REVIEWER, ADMIN), quotas config per user | `current_user` FastAPI dependency, `/auth/*`, `/me` | — | DB down → 503. Token theft → short TTL + revocation | Token lookup cached in a `cachetools.TTLCache` for 60 s |
| **content** | Read model of textbooks: documents, section tree, chunks, topic taxonomy, active index version | `ContentQuery` (chunk by id, section path, topic tree), `/topics`, `/sources/{chunkId}` | DB | Index version mismatch → `active_index_version` switches atomically | Read-only and tiny, so cache the topic tree in memory |
| **retrieval** | Query embedding, hybrid search (dense + FTS + RRF), filters, rerank, context packing | `async Retriever.search(RetrievalQuery) -> list[ScoredChunk]`, `/search` | content, inference (embed), TEI | **Embedder down → FTS-only fallback.** Reranker down → skip rerank. Both are logged and flagged in the response | HNSW index handles <100k chunks trivially. Rerank is the latency hotspot |
| **inference** (gateway) | The only path to any model. Model registry, prompt templates, token caps, per-user quotas, global concurrency, priority queue, timeouts, circuit breaker, kill switch, usage accounting | `LlmGateway.chat/stream/structured/embed` (async), `/system/capabilities` | Ollama/vLLM/TEI over HTTP | Down/slow → circuit opens and fails fast with `AiUnavailable`. Queue full → 429/503 + `Retry-After` | One semaphore per backend. Scale by adding an inference box and pointing the URL at it |
| **tutor** | Conversations, RAG answering, citation mapping, detail levels, comparison mode | `/tutor/conversations/*` (SSE) | retrieval, inference, content | LLM down → 503 with "search instead" hint. Client disconnect → the answer is still persisted | Bounded by the GPU, not the app |
| **questionbank** | Questions (immutable versions), options, topics, sources, validation records, reviews, reports | `QuestionQuery`, `QuestionCommands`, `/admin/questions/*`, `/questions/{id}/report` | content | None AI-related | Simple CRUD |
| **generation** | Async jobs that generate questions/flashcards from chunks, then run validators and dedup | `GenerationService.enqueue(spec)`, `/admin/generation-jobs` | questionbank, retrieval, inference, jobs | LLM down → jobs stay queued with backoff, no user impact. Invalid JSON → retry ≤2, then reject | Runs on low priority. Only uses free LLM slots or a night window |
| **assessment** | Quiz and exam sessions, blueprints, fixed item sets, answers, scoring, deadlines, auto-submit | `/quizzes/*`, `/exams/*`, `/blueprints`. Publishes `AnswerSubmitted`, `SessionSubmitted` | questionbank, learning (selection API only) | DB down → client buffers answers. Restart → deadline is server-side, and a job auto-submits | Writes are one row per answer, trivial |
| **learning** | Mastery projection (EMA), priority scoring, adaptive selection, question spaced repetition, recommendations | `AdaptiveSelector.select(user, spec)`, `MasteryQuery`, `/recommendations` | content, questionbank (read) | Pure deterministic Python, so only the DB can fail. Projection lag → rebuildable from events | Recompute per user on event. Full replay is O(answers) |
| **flashcards** | Cards (system/user), FSRS scheduling, review log | `/flashcards/*`. Publishes `FlashcardReviewed` | content | None AI-related | — |
| **analytics** | Dashboard aggregates (read-only SQL views over answers/sessions/reviews) | `/analytics/*` | learning, assessment (read) | Slow queries → use materialized views refreshed by a job | Materialize when answers pass ~1M |
| **agent** | Tool registry, tool-calling loop, authorization, confirmation of write actions, audit log | `/tutor/...` with `mode=agent` | learning, assessment, retrieval, inference | Model calls a bad tool or args → validation rejects it and the model gets the error (max 4 iterations) | Same GPU bound |
| **jobs** (infra) | `job` table, leasing, retries, backoff, periodic jobs (worker loop + `SKIP LOCKED`, woken by `LISTEN/NOTIFY`) | `enqueue(session, job)` (same transaction as the caller), `@job_handler("type")` | DB | Crash mid-job → the lease expires and the job is reclaimed. Poison job → `FAILED` after N attempts | Single worker process. Concurrency per job type |
| **admin** | Review UI backend, ingestion run status, kill switch, quotas | `/admin/*` (ADMIN/REVIEWER) | several | — | — |

**Why not Celery, Dramatiq, arq or Procrastinate?** Celery, Dramatiq and arq need Redis or RabbitMQ. Procrastinate is Postgres-backed and a reasonable alternative. The deciding factor for a ~150-line `job` table of your own is that **enqueueing is a plain `INSERT` in the caller's SQLAlchemy transaction**, which gives you a transactional outbox with no extra machinery. It also gives you **LLM-aware priority** (pause background work while chat is busy) and stays fully transparent.

---

## 5. Frontend architecture (web, iOS, Android)

**Decision:** a single **Expo** app with **Expo Router** and web output via **react-native-web**. **Not Next.js.** Everything is behind a login (no SEO need), a second framework doubles routing, auth and build work, and Expo's web export is a static SPA that Caddy can serve.

```mermaid
flowchart TB
    subgraph app["apps/mobile: Expo + Expo Router + TypeScript"]
        routes["app/ routes<br/>(auth) (tabs)/dashboard, tutor, quiz, exam, flashcards, settings"]
        features["features/*<br/>screen logic per domain"]
        ui["ui/: design system<br/>Tamagui or NativeWind + primitives"]
        api["api/: generated client<br/>openapi-typescript + openapi-fetch"]
        state["TanStack Query: server state<br/>Zustand: tiny local UI state"]
        offline["offline/<br/>exam answer outbox + flashcard review outbox"]
        storage["secure storage: expo-secure-store / httpOnly cookie on web<br/>local DB: expo-sqlite"]
        sse["streaming: expo/fetch for SSE"]
    end
    routes --> features --> ui
    features --> state --> api
    features --> offline --> storage
    features --> sse
```

Key points:

- **Generated API client.** CI fails if the generated client doesn't type-check against the app. This is your contract test.
- **Auth storage.** Native apps keep an opaque refresh token in `expo-secure-store`. The web app uses `HttpOnly; Secure; SameSite=Strict` cookies, so no token is ever reachable from JS on web.
- **Streaming chat.** React Native's built-in `fetch` doesn't stream. Use `expo/fetch` (stream support) or an SSE library. Verify on all three platforms early, because this is the most common RN gotcha.
- **Offline-tolerant exam.** Each answer goes into a local outbox (`expo-sqlite`) and is sent with an idempotent `PUT /quizzes/{id}/answers/{position}`. The timer *displays* client-side but the **deadline lives on the server**. On reconnect the outbox drains. If the deadline passed, the server already auto-submitted with what it had. Tell the user this.
- **Offline flashcards.** Download the due queue (say the next 200 cards), review offline, and sync the review log (append-only, idempotent by client-generated UUID).
- **Capabilities.** On launch, call `GET /system/capabilities` (`{tutor: up|degraded|off, generation: …}`). When AI is down, the AI features grey out and nothing else changes.
- **Rendering.** Answers are Markdown with `[S1]`-style citations rendered as tappable chips that open a source sheet (book · chapter · page · snippet). **Never render raw HTML or remote images from model output** (exfiltration vector, see §12).
- **Charts.** Pick a library that works on web *and* native (e.g. `react-native-gifted-charts`, or Victory on web with a native fallback). Spike this in M0, because Skia-based libraries are heavy on web.
- **E2E.** Playwright against the web build in CI. Maestro for native flows later (optional).

---

## 6. RAG: ingestion and retrieval

### 6.1 Ingestion pipeline (Python, offline, idempotent)

```mermaid
flowchart LR
    pdf[("PDF")] --> s1["1 Parse<br/>Docling: layout, reading order,<br/>headings, tables<br/>PyMuPDF: page map, fallback text"]
    s1 --> a1[("artifacts/parsed/*.json")]
    a1 --> s2["2 Normalize<br/>diacritics ş→ș ţ→ț, ligatures,<br/>de-hyphenation, header/footer removal,<br/>whitespace, NFC"]
    s2 --> s3["3 Structure<br/>section tree with page spans<br/>+ topic mapping YAML (curated)"]
    s3 --> a3[("artifacts/structured/*.json")]
    a3 --> s4["4 Chunk<br/>section-bounded, 350–600 tok,<br/>~12% overlap, tables separate,<br/>heading-path prefix"]
    s4 --> a4[("artifacts/chunks/*.jsonl<br/>content_hash per chunk")]
    a4 --> s5["5 Embed (changed only)<br/>bge-m3 via the SAME endpoint<br/>the API uses"]
    s5 --> s6["6 Load<br/>upsert into content.* under new index_version"]
    s6 --> s7["7 Verify + switch<br/>sanity checks, eval smoke test,<br/>flip active_index_version"]
```

| Concern | Design |
|---|---|
| **Shared code** | Text normalization (`reziai.content.normalize`), chunk models and the embedding client live in workspace packages that both ingestion and the API import. Query-time normalization is then guaranteed to match index-time normalization. Ingestion still ships as a **separate image**, so the API image stays free of Docling/torch (several GB). |
| **Execution** | `docker compose run --rm ingest --book harrison --from-stage chunk`. Every stage is a pure function of (input artifact + config) and writes a content-addressed artifact, so you can rerun from any stage. |
| **Incremental re-index** | Chunks carry `content_hash = sha256(normalized_text + heading_path)`. Unchanged hashes reuse their embedding. A changed chunking config produces a new `index_version`, built in full alongside the old one, then switched atomically. Old versions are deleted after N days. |
| **Why Docling + PyMuPDF** | Docling gives structure (headings, tables, reading order across two-column layouts) but is slow, which is fine for a one-off batch, especially with GPU. PyMuPDF is fast and exact about pages: use it to **verify page numbers** for every Docling block, and as a fallback for pages Docling mangles. |
| **Topic taxonomy** | Curated by hand once: `taxonomy/topics.yaml` maps textbook sections to `subject > chapter > subtopic` and to exam blueprint weights. **It's the backbone of adaptive learning and blueprints, so don't let an LLM invent it.** An LLM can draft it, and you correct it. |
| **Chunk metadata** | `document_id, section_id, heading_path[], page_start, page_end, topic_id, chunk_type (text/table/list), token_count, index_version`. |
| **Contextual prefix** | The embedding input is `"{Book} > {Chapter} > {Section}\n\n{text}"`. This is cheap and consistently improves recall for short passages. The stored display text stays clean. |
| **Tables** | One chunk per table: caption + Markdown table. Large tables are split by row groups, repeating the header row. |
| **Failure modes** | Parse failure on a page → logged and PyMuPDF fallback. Embed endpoint down → the stage retries with backoff and resumes from the last batch (embeddings are written per batch). Bad run → the old index stays active. |

### 6.2 Retrieval (online, `reziai.retrieval`)

The eval harness calls this exact `Retriever` in-process, so you measure the code that runs in production rather than a re-implementation.

```mermaid
sequenceDiagram
    participant C as Client
    participant T as tutor
    participant R as retrieval
    participant G as LlmGateway
    participant P as Postgres
    participant K as Reranker (TEI)

    C->>T: question (+ conversation id, filters, detail level)
    T->>G: condense follow-up into a standalone query (skip if first turn or LLM busy)
    T->>R: search(query, filters, k=8)
    R->>G: embed(query)  [fallback: FTS only]
    R->>P: one SQL: dense top-50 ∪ FTS top-50 → RRF → filter
    P-->>R: 50 candidates
    R->>K: rerank(query, 30)  [fallback: RRF order]
    K-->>R: scores
    R-->>T: top 6–8 + scores + retrieval_mode
    T->>T: grounding gate: best score < τ → "not in bibliography" path
    T->>G: stream(answer prompt with [S1..Sn])
    G-->>C: SSE tokens
    T->>T: validate citations, map to book/chapter/page, persist message
    T-->>C: final event: citations + grounding status
```

**Hybrid search in one query (RRF, k = 60):**

```sql
WITH q AS (SELECT :embedding::vector AS emb,
                  websearch_to_tsquery('ro_unaccent', :text) AS tsq),
dense AS (
  SELECT c.id, row_number() OVER (ORDER BY e.embedding <=> q.emb) AS r
  FROM content.chunk c
  JOIN content.chunk_embedding e ON e.chunk_id = c.id AND e.model = 'bge-m3'
  CROSS JOIN q
  WHERE c.index_version = :v AND (:doc IS NULL OR c.document_id = :doc)
  ORDER BY e.embedding <=> q.emb LIMIT 50),
lex AS (
  SELECT c.id, row_number() OVER (ORDER BY ts_rank_cd(c.tsv, q.tsq) DESC) AS r
  FROM content.chunk c CROSS JOIN q
  WHERE c.index_version = :v AND c.tsv @@ q.tsq
    AND (:doc IS NULL OR c.document_id = :doc)
  ORDER BY ts_rank_cd(c.tsv, q.tsq) DESC LIMIT 50)
SELECT id, SUM(1.0 / (60 + r)) AS score
FROM (SELECT * FROM dense UNION ALL SELECT * FROM lex) u
GROUP BY id ORDER BY score DESC LIMIT 50;
```

`ro_unaccent` is a custom text search configuration: `romanian` stemmer + `unaccent`. Users type without diacritics, while the textbooks have them.

Notes:

- **The filtered vector search caveat.** HNSW with selective `WHERE` filters can return fewer than `LIMIT` rows. With pgvector ≥ 0.8, set `hnsw.iterative_scan = relaxed_order`. Your corpus is small (~20–40k chunks), so an exact scan with a filter is also only a few ms. Measure before you tune.
- **Comparison mode** ("compare X vs Y"): the LLM, or a cheap regex for "vs / comparativ", extracts the entities. Run retrieval **per entity**, merge with a per-entity quota, and prompt for a table.
- **Detail levels** (`brief | standard | in-depth`) select prompt variants and output token caps, not different retrieval.
- **Grounding contract.** The model must cite `[S#]` for every claim drawn from sources, and put anything else in a section labelled **"Not verified in the bibliography."** Post-processing removes citations to non-existent `S#` and computes `grounding = full | partial | none`, which the UI shows as a badge.
- **Bibliography search (`/search`) doesn't need the LLM**, and with FTS fallback it doesn't even need the embedder. It's your always-on feature.

---

## 7. LLM inference and orchestration

```mermaid
flowchart LR
    subgraph callers
        tutor
        agent
        generation
        retrieval
    end
    subgraph gw["LlmGateway (inference module)"]
        ks{"kill switch<br/>+ feature flags"}
        quota{"per-user quota<br/>tokens/day, req/min"}
        caps["token caps<br/>input trim, max_tokens"]
        pq["priority admission<br/>interactive slots: 2<br/>background slots: 1<br/>queue ≤ 20, wait ≤ 20 s"]
        cb["httpx timeouts · circuit breaker (~40 LOC)<br/>tenacity retry ≤ 1 (idempotent only)"]
        acct["usage accounting<br/>llm_usage, metrics"]
    end
    subgraph backends["OpenAI-compatible backends"]
        ol["Ollama /v1"]
        vl["vLLM /v1 (later)"]
        tei["TEI /rerank"]
    end
    callers --> ks --> quota --> caps --> pq --> cb --> backends
    cb --> acct
```

| Topic | Decision |
|---|---|
| **Abstraction** | Your own `LlmGateway` class over the official **`openai` Python SDK** (`AsyncOpenAI(base_url=…)`), which talks to Ollama, vLLM, llama.cpp and TEI's OpenAI-compatible routes alike. Concurrency slots are `asyncio.Semaphore`s, and the bounded queue is enforced with `asyncio.wait_for` on slot acquisition. Models are referenced by **role** (`tutor`, `generator`, `judge`, `embedder`, `reranker`) mapped to concrete model ids in config. |
| **Serving** | **Ollama** first: one container, simple model management, CPU fallback, runs chat and bge-m3 embeddings together. Set `OLLAMA_NUM_PARALLEL=2`, `OLLAMA_MAX_LOADED_MODELS=2`, and `keep_alive` long. **vLLM** only when (a) you have ≥24 GB VRAM *and* (b) concurrency matters. It pre-allocates most VRAM (`gpu_memory_utilization`), which conflicts with co-hosting embeddings and the reranker on one card. Because the contract is OpenAI-compatible, switching is a config change, and the eval harness tells you whether it was worth it. |
| **Models to evaluate** | Chat: the current Qwen generation (e.g. Qwen3 8B/14B dense, or the 30B-A3B MoE if VRAM allows), compared against Gemma 3 and Mistral Small. **Romanian medical fluency is the deciding factor, not English benchmarks.** Use Q4_K_M/Q5 GGUF on 12–16 GB, Q8 or AWQ on 24 GB. Embeddings: `bge-m3` (1024-d, multilingual). Reranker: `bge-reranker-v2-m3` (multilingual). Plain `bge-reranker-base/large` is English/Chinese only and **wrong for Romanian**. |
| **Structured output** | Define the output as a **Pydantic model**, pass `Model.model_json_schema()` as `response_format` (vLLM: guided decoding; Ollama: `format` schema, but verify your Ollama version honours it via `/v1`), then **always validate again** with `Model.model_validate_json()` (strict mode + `model_validator`s for cross-field rules). Constrained decoding guarantees shape, not content. |
| **Prompts** | Versioned files in `/prompts` (`tutor.answer.ro.v3.st`), loaded at startup. The prompt id+version is stored on every message and generated item. No prompt-management platform. |
| **Limits (defaults, configurable)** | Input ≤ 6k tokens (system + context + last 6 turns; older turns summarized), output ≤ 1,024 chat / 2,048 generation, TTFT timeout 30 s, total 120 s, ≤ 30 tutor messages/user/day and ≤ 200k tokens/user/day during the public phase, ≤ 4 agent tool iterations. |
| **Kill switch** | `system_setting.inference.enabled` plus per-feature flags, cached for 5 s and toggled via `/admin/system/inference`. There's also an env var override for when the DB itself is the problem. |
| **Caching** | (1) Query-embedding cache (`cachetools.LRUCache`, keyed by normalized text). (2) Retrieval result cache (keyed by query + filters + index version, 10 min). (3) **No semantic answer cache.** Serving a cached answer to a *similar* medical question is a correctness risk. Question explanations are generated once and stored, which is the cache that matters. |
| **Background vs interactive** | Generation runs in the `worker` process with its own single slot. It only proceeds when the `api` heartbeat shows no interactive load in the last N seconds, or within a configured night window. GPU contention can't degrade chat (§4.2). |

**Failure behaviour summary:**

| Failure | User-visible effect | Mechanism |
|---|---|---|
| Ollama down | Tutor/agent unavailable. Search falls back to keyword. Everything else normal | Circuit breaker, capabilities endpoint, FTS fallback |
| GPU OOM / saturated | 503 + `Retry-After` on chat. Background jobs pause | Bounded queue, slot accounting |
| Slow inference | Streaming hides latency. Hard timeout cancels the request | TTFT + total timeouts |
| DB down | API returns 503. Clients buffer exam answers and flashcard reviews | Readiness probe, client outbox |
| Network drop mid-stream | The answer is persisted server-side. The client refetches the conversation | Server completes generation independently of the SSE connection (bounded by timeout) |
| App restart | Jobs reclaimed after lease expiry. Exams continue (server deadline) | Leases, `deadline_at` |

**Health design:** `/health/ready` checks **the DB only** (`/health/live` just returns 200). The LLM is **not** part of readiness, or Docker/Caddy would take the whole app down when the GPU dies. LLM health is a separate indicator exposed through `/system/capabilities` and metrics.

---

## 8. Adaptive learning

**Principle:** the **answer log is the source of truth**. Mastery is a *projection* that can be recomputed. That's what makes BKT/IRT a later drop-in: replay the same events through a different `MasteryModel`.

```mermaid
flowchart LR
    ans["AnswerSubmitted<br/>FlashcardReviewed"] --> proj["Mastery projector<br/>(MasteryModel strategy)"]
    proj --> utm[("user_topic_mastery")]
    ans --> uqs[("user_question_state<br/>seen, wrong, due_at")]
    utm --> prio["Topic priority scorer"]
    bp[("blueprint weights")] --> prio
    prio --> sel["AdaptiveSelector<br/>composition + question picking"]
    uqs --> sel
    qb[("approved questions")] --> sel
    sel --> quiz["Quiz session (fixed items)"]
```

**Mastery (EMA), per user × topic, propagated up the topic tree with weights:**

- Observation `s ∈ [0,1]`: CS correct = 1, otherwise 0. CM = points / 5. A flashcard counts as an observation with weight 0.5 (Again = 0, Hard = 0.6, Good = 0.85, Easy = 1).
- `m ← m + α·w·(s − m)`, with `α = 0.25`, prior `m₀ = 0.5`.
- `confidence = 1 − e^(−attempts/5)`. Low-confidence topics get an exploration bonus.

**Topic priority:**

```
priority = 0.40·(1 − m)
         + 0.25·(1 − e^(−Δdays/14))      // forgetting since last practice
         + 0.20·blueprint_weight          // exam relevance
         + 0.15·recent_error_rate(14d)
         + 0.10·(1 − confidence)          // explore unseen topics
```

All weights live in config. Unit-test the scorer against hand-computed fixtures.

**Quiz composition** (default, configurable): 55 % from the top-priority topics, 25 % **due review items** (previously wrong questions whose `due_at ≤ now`, scheduled with SM-2-lite intervals of 1, 3, 7, 14, 30 days, reset on a wrong answer), 20 % blueprint coverage. Constraints: exclude questions seen in the last 14 days unless they're due reviews, target difficulty near the topic's mastery band, honour explicit includes/excludes (e.g. "no cardiology").

**Difficulty** starts as the LLM's label (unreliable) and is **recalibrated empirically** from the global correct rate once a question has ≥ 30 attempts. This is also the dataset for IRT later.

**Extension point:** a `typing.Protocol`: `class MasteryModel(Protocol): def update(self, s: State, o: Observation) -> State: ...; def estimate(self, s: State) -> float: ...`. Add BKT as a second implementation, compare offline by replaying the log and measuring next-answer prediction (AUC/log-loss). That's a good learning project.

**Failure and scaling:** pure Python, no AI. The offline replay for comparing models runs in a notebook against the same package. Projection updates are idempotent per `answer_id`. A full rebuild for a user takes milliseconds.

---

## 9. Flashcards and spaced repetition

- **Algorithm: FSRS** (not SM-2). It's open and gives measurably better retention per review. The official `fsrs` Python package provides both the scheduler and the parameter optimizer, so there's nothing to port. Store `stability, difficulty, reps, lapses, state, due_at`. Per-user parameter optimization can come later, as a worker job running the optimizer over `flashcard_review_log`.
- **Sources:** user-created cards, and generated cards from chunks (same pipeline as questions, lighter validation: grounding check + dedup + optional review).
- **Integration:** `FlashcardReviewed` events feed mastery (§8).

---

## 10. Question generation and validation

```mermaid
stateDiagram-v2
    [*] --> QUEUED: enqueue(spec: topic, type, difficulty, n)
    QUEUED --> GENERATING
    GENERATING --> SCHEMA_CHECK
    SCHEMA_CHECK --> REJECTED: invalid after 2 retries
    SCHEMA_CHECK --> RULE_CHECK
    RULE_CHECK --> REJECTED: rule violation
    RULE_CHECK --> GROUNDING_CHECK
    GROUNDING_CHECK --> REJECTED: unsupported option or answer
    GROUNDING_CHECK --> DEDUP
    DEDUP --> REJECTED: duplicate
    DEDUP --> AUTO_VALIDATED
    AUTO_VALIDATED --> APPROVED: human review
    AUTO_VALIDATED --> REJECTED: human review
    APPROVED --> RETIRED: reports or bad stats
    APPROVED --> APPROVED: edit creates a new version
```

| Stage | What it does |
|---|---|
| **Source selection** | Pick 1–3 adjacent chunks from one section, under-covered topics first (`questions per topic` vs blueprint). **Topic tags come from the chunk's section mapping, not from the LLM.** |
| **Generate** | `generator` model, JSON Schema output: `stem, type, options[5]{label,text,correct,explanation}, overall_explanation, difficulty, source_quotes[]{chunk_id, quote}`. Prompt includes the exam style and few-shot examples of good items. |
| **Schema check** | `GeneratedQuestion.model_validate_json()` (Pydantic strict mode). |
| **Rule check** (deterministic) | Exactly 5 options. CS has exactly 1 correct, CM has 2–4. No "all/none of the above". Options are distinct. Lengths are within bounds. Every `source_quotes[].quote` **actually appears** in the cited chunk (fuzzy match ≥ 0.9). This last one is a cheap, strong hallucination filter. |
| **Grounding check** | A separate `judge` call, a different prompt and ideally a different model family. It gets the passage plus each option and returns `SUPPORTED_TRUE / SUPPORTED_FALSE / NOT_IN_SOURCE` per option. The answer key must agree with the judge's verdicts, and no option may be `NOT_IN_SOURCE`. |
| **Dedup** | Normalized-text hash (exact), then stem embedding cosine ≥ 0.92 against approved questions in the same topic (near duplicates). |
| **Human review** | Admin UI shows the question next to the source passage, with one-key approve/reject/edit. **Exams draw only from `APPROVED`.** Practice quizzes may include `AUTO_VALIDATED` with a visible "unreviewed" badge (user opt-in). |
| **Post-release** | Users can report a question. Questions with ≥ N reports, or a suspicious item statistic (e.g. a high scorer group does worse than a low one, i.e. negative discrimination), go back to review. |
| **Metadata** | `generation_id, model, prompt_version, params, source chunk ids, judge verdicts, created_at`, so every bad item is traceable. |

**Be realistic:** a local 8–14B model will produce many items that fail validation, and the judge itself is fallible in Romanian medical text. **The human review step is the actual quality gate.** The automated stages reduce your review load and give you measurable funnel metrics (pass rate per stage per model and prompt version), which is the AI-engineering learning value.

**Generation never runs during an exam.** Exams and quizzes are assembled from the bank. If the bank is too small for a blueprint, the API says so (`409 INSUFFICIENT_QUESTIONS`, with a per-topic shortfall) instead of generating on the fly.

---

## 11. AI agent and tool calling

**Design for small local models:** use **few, coarse-grained, deterministic tools**. Multi-step tool chaining is where 8–14B models fail. "Create a 30-question quiz on my worst topics in the last two weeks, excluding cardiology" should be **one tool call**:

```json
{"tool": "createAdaptiveQuiz",
 "args": {"questionCount": 30, "focus": "WEAKEST", "windowDays": 14,
          "excludeSubjects": ["cardiologie"]}}
```

The deterministic `AdaptiveSelector` does the work. The LLM only maps language to parameters.

| Tool | Kind | Notes |
|---|---|---|
| `searchBibliography(query, filters)` | read | Same `Retriever` |
| `getUserPerformance(windowDays, groupBy)` | read | Aggregates only |
| `getWeakTopics(windowDays, limit, excludeSubjects)` | read | |
| `getQuizHistory(limit)` | read | |
| `getStudyRecommendations()` | read | Deterministic recommender |
| `createAdaptiveQuiz(spec)` | **write** | Requires confirmation |
| `generateStudyPlan(days, hoursPerDay)` | write | Plan built deterministically from priorities. The LLM only phrases it |

**Safety rules (non-negotiable):**

1. **Identity is never an argument.** Each tool is a Python function whose argument model is generated from a Pydantic class. The `user_id` is injected from the request context (a `ToolContext` built from the `current_user` dependency, or `RunContext.deps` if you use Pydantic AI), so it isn't part of the schema the model sees. The model can't name another user.
2. Arguments are validated by the tool's Pydantic model (`question_count: conint(ge=1, le=200)`, subjects as an `Enum` built from the taxonomy). Validation errors go back to the model as tool results.
3. **Write tools are two-phase.** The model proposes, the UI shows a confirmation card ("Create a 30-question quiz: Gastro 9, Nefro 8, …?"), and only the user's click executes it. This is also your prompt-injection firewall.
4. Tool allowlist per role. No raw SQL, no generic HTTP, no filesystem.
5. Every call is audited in `agent_tool_call` (args, outcome, latency).
6. At most 4 tool iterations per turn, and tool output is size-capped before it goes back to the model.

---

## 12. Network and security architecture

```mermaid
flowchart LR
    internet((Internet)) --> cfe["Cloudflare edge<br/>TLS, WAF, rate-limit rule,<br/>Access for /admin + Grafana"]
    cfe -- "tunnel (outbound from server)" --> cfd
    subgraph host["Ubuntu host: no inbound ports, ufw default deny, SSH only via Tailscale or LAN"]
        subgraph net_edge["docker network: edge"]
            cfd[cloudflared]
            caddy[Caddy]
        end
        subgraph net_app["docker network: app (internal: true)"]
            apisvc[api]
            wrk[worker]
            pg[(postgres)]
            ol[ollama]
            tei[tei]
        end
        subgraph net_obs["docker network: obs (internal)"]
            prom[prometheus]
            graf[grafana]
            loki[loki]
            alloy[alloy]
        end
    end
    cfd --> caddy --> apisvc
    cfd -- "grafana.domain (Access-protected)" --> graf
    apisvc --> pg
    apisvc --> ol
    apisvc --> tei
    wrk --> pg
    wrk --> ol
    prom --> apisvc
```

### 12.1 Authentication and sessions
- Email + password with **Argon2id** (`argon2-cffi`), and email verification before the public launch. Writing this small auth layer yourself (~300 lines) is simpler than adopting an auth framework, and you control token storage.
- **Opaque tokens stored hashed in Postgres** (not JWTs). You have one backend, so statelessness buys nothing, and opaque tokens make logout and revocation trivial. Access token TTL 15 min, refresh 30 days, rotating with reuse detection.
- Web: `HttpOnly` cookies + CSRF protection (SameSite=Strict + a double-submit CSRF token checked by a dependency on state-changing routes). Native: `Authorization: Bearer`.
- Public phase: add OIDC login (Google). **If you offer any third-party login on iOS, Apple requires Sign in with Apple as well.** At that point, consider Keycloak or a managed IdP behind the same `identity` interface.

### 12.2 Authorization and isolation
- Roles: `USER`, `REVIEWER`, `ADMIN`, enforced with route dependencies (`Depends(require_role("ADMIN"))`), applied per router so a new admin route can't forget them.
- **Ownership:** every user-owned repository function takes `user_id` as a required keyword argument supplied from `current_user`. That user id is never read from the request path. Back it with an integration test per endpoint that tries user B's ids with user A's token. Postgres RLS is optional defence in depth. Skip it initially.

### 12.3 Rate limiting and quotas
- Cloudflare free rate-limit rule as the outer layer (e.g. auth endpoints).
- The `limits` library (in-memory, so it's correct only while there is **one `api` process**) per user × endpoint class. LLM token quotas persisted in `llm_usage`.

### 12.4 Prompt injection
- **Untrusted inputs:** user messages, user-created flashcards, and anything a future shared/UGC feature adds. Textbook chunks are low risk but are still wrapped as data in `<source id="S1">…</source>`, with an instruction to treat source content as data.
- **Impact is contained by design:** tools are user-scoped, write tools need a UI click, and there's no DB/infra access.
- **Output side:** sanitize Markdown, strip HTML, and **disallow images and links** to non-allowlisted hosts in model output. Rendered image URLs are the classic data-exfiltration channel.

### 12.5 Secrets and data
- Secrets: `.env` files outside git and Docker Compose `secrets:`. Optionally commit them encrypted with **sops + age**. GitHub Actions secrets only for registry/deploy.
- DB roles: `reziai_app` (DML on app schemas, no DDL), `reziai_migrator` (Alembic, DDL), `reziai_ingest` (write on `content` only), `grafana_ro` (read-only on analytics views).
- Postgres, Ollama and TEI are **never published to the host network**. Ollama has no authentication at all.
- PDFs live on a host volume mounted read-only into the ingestion container. They're never served. Consider LUKS full-disk encryption on the server.
- Backups are encrypted client-side (restic).

### 12.6 Legal and compliance (architecturally relevant)
- **Copyright:** a personal, self-hosted index of books you own is one thing. Serving passages to the public is another. Cap displayed snippets (e.g. ≤ ~300 characters), never expose the PDFs, and **get the publishers' position before going public**. Generated questions and explanations are derivative but transformative. Ask a lawyer, not an architect.
- **Medical disclaimer:** educational use only, not clinical advice. Show it in the UI and in the tutor system prompt.
- **GDPR (public phase):** privacy policy, data export (`GET /me/export`), account deletion (hard-delete user data and conversations, keep anonymized answer statistics), and a retention policy for conversations.

---

## 13. Database schema

Schemas: `identity`, `content`, `qb` (question bank), `learn` (assessment, learning, flashcards), `ai` (conversations, usage, jobs, agent audit), `eval`.

```mermaid
erDiagram
    APP_USER ||--o{ AUTH_TOKEN : has
    APP_USER ||--o{ QUIZ_SESSION : takes
    APP_USER ||--o{ USER_TOPIC_MASTERY : has
    APP_USER ||--o{ USER_QUESTION_STATE : has
    APP_USER ||--o{ FLASHCARD_STATE : has
    APP_USER ||--o{ CONVERSATION : owns

    SOURCE_DOCUMENT ||--o{ DOC_SECTION : contains
    DOC_SECTION ||--o{ DOC_SECTION : parent
    DOC_SECTION ||--o{ CHUNK : split_into
    CHUNK ||--o{ CHUNK_EMBEDDING : embedded_as
    TOPIC ||--o{ TOPIC : parent
    TOPIC ||--o{ DOC_SECTION : maps

    QUESTION ||--|{ QUESTION_OPTION : has
    QUESTION }o--o{ TOPIC : tagged
    QUESTION }o--o{ CHUNK : sourced_from
    QUESTION ||--o{ QUESTION_VALIDATION : checked_by
    QUESTION ||--o{ QUESTION_REVIEW : reviewed_by
    GENERATION_RUN ||--o{ QUESTION : produced

    EXAM_BLUEPRINT ||--o{ QUIZ_SESSION : configures
    QUIZ_SESSION ||--|{ QUIZ_ITEM : fixed_items
    QUIZ_ITEM }o--|| QUESTION : references_version
    QUIZ_ITEM ||--o| ANSWER : answered

    FLASHCARD ||--o{ FLASHCARD_STATE : scheduled
    FLASHCARD ||--o{ FLASHCARD_REVIEW_LOG : reviewed
    FLASHCARD }o--o| CHUNK : from

    CONVERSATION ||--o{ MESSAGE : contains
    MESSAGE ||--o{ AGENT_TOOL_CALL : invoked
```

Key tables (abbreviated; `id` = UUIDv7 unless noted, all `*_at` are `timestamptz`):

```sql
-- identity
app_user(id, email citext unique, password_hash, display_name, role, status, locale, created_at)
auth_token(id, user_id, token_hash bytea unique, kind, family_id, device, expires_at, revoked_at)

-- content (written by ingestion, read by API)
source_document(id, code unique, title, edition, file_sha256, page_count)
ingestion_run(id, document_id, index_version, pipeline_version, config jsonb, status, stats jsonb, started_at, finished_at)
topic(id, path ltree unique, subject_code, name, level, blueprint_weight numeric)
doc_section(id, document_id, parent_id, level, ordinal, title, page_start, page_end, topic_id)
chunk(id bigint, document_id, section_id, index_version, ordinal, chunk_type, heading_path text[],
      text, tsv tsvector GENERATED ALWAYS AS (to_tsvector('ro_unaccent', text)) STORED,
      page_start, page_end, token_count, content_hash)
      -- GIN(tsv), btree(index_version, document_id)
chunk_embedding(chunk_id, model, embedding vector(1024), PRIMARY KEY(chunk_id, model))
      -- HNSW (embedding vector_cosine_ops) WHERE model = 'bge-m3'
system_setting(key primary key, value jsonb, updated_at)   -- active_index_version, kill switch

-- qb
question(id, version int, type CS|CM, stem, difficulty_label, difficulty_empirical, status,
         origin GENERATED|IMPORTED|MANUAL, generation_run_id, content_hash, stem_embedding vector(1024),
         created_at, approved_at, approved_by, PRIMARY KEY(id, version))   -- approved versions immutable
question_option(question_id, version, label, text, is_correct, explanation)
question_topic(question_id, topic_id)
question_source(question_id, version, chunk_id, quote)
question_validation(id, question_id, version, validator, verdict, score, details jsonb, created_at)
question_review(id, question_id, version, reviewer_id, decision, comment, created_at)
question_report(id, question_id, user_id, reason, comment, created_at, resolved_at)
generation_run(id, spec jsonb, model, prompt_version, params jsonb, tokens_in, tokens_out, created_at)

-- learn
exam_blueprint(id, name, question_count, duration_min, scoring_rule, distribution jsonb, active)
quiz_session(id, user_id, kind PRACTICE|ADAPTIVE|EXAM, blueprint_id, spec jsonb, status,
             started_at, deadline_at, submitted_at, score, max_score)
quiz_item(session_id, position, question_id, question_version, PRIMARY KEY(session_id, position))
answer(id, session_id, position, user_id, selected char(1)[], answered_at, time_ms,
       points numeric, is_correct, UNIQUE(session_id, position))          -- idempotent upsert
user_topic_mastery(user_id, topic_id, model, mastery, confidence, attempts, correct,
                   last_practiced_at, PRIMARY KEY(user_id, topic_id, model))
user_question_state(user_id, question_id, times_seen, times_wrong, last_seen_at, review_due_at, interval_days)
flashcard(id, owner_id NULL=system, front, back, topic_id, source_chunk_id, origin, status, created_at)
flashcard_state(user_id, flashcard_id, stability, difficulty, reps, lapses, state, due_at, last_review_at)
flashcard_review_log(id client-uuid, user_id, flashcard_id, rating, reviewed_at, elapsed_days, scheduled_days)

-- ai
conversation(id, user_id, title, created_at, updated_at)
message(id, conversation_id, role, content, citations jsonb, grounding, model, prompt_version,
        retrieval_mode, tokens_in, tokens_out, ttft_ms, total_ms, created_at)
agent_tool_call(id, message_id, user_id, tool, args jsonb, status, result_summary, latency_ms, created_at)
llm_usage(user_id, day, feature, requests, tokens_in, tokens_out, PRIMARY KEY(user_id, day, feature))
job(id, type, payload jsonb, priority, status, attempts, max_attempts, run_after, lease_until, last_error, created_at)
     -- index (status, priority DESC, run_after) WHERE status = 'READY'

-- eval
eval_dataset(id, name, version, kind), eval_item(id, dataset_id, input jsonb, expected jsonb)
eval_run(id, dataset_id, config jsonb, git_sha, started_at), eval_result(run_id, item_id, metrics jsonb, output jsonb)
```

Notes:
- **Question versioning** (`id, version`): quiz items reference an exact version, so editing a question never changes a past exam's results.
- **`chunk_embedding.model`** lets you load a second embedding model next to the first one for comparison. For a different dimension, the eval scripts create a side table (`eval.chunk_embedding_<model>`).
- `stem_embedding` is used only for dedup.

---

## 14. API design (representative)

REST, JSON, `/api/v1`, OpenAPI 3.1 generated by FastAPI from the Pydantic request/response models (one `APIRouter` per module). Errors use **RFC 9457 problem+json** with stable `type` codes (`ai-unavailable`, `quota-exceeded`, `insufficient-questions`, …). Pagination is cursor-based.

| Area | Endpoint | Notes |
|---|---|---|
| Auth | `POST /auth/register`, `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout` | Cookie on web, token body on native |
| Me | `GET /me`, `GET /me/export`, `DELETE /me` | GDPR |
| System | `GET /system/capabilities` | `{tutor:"up", search:"degraded:keyword-only", generation:"paused"}` |
| Content | `GET /topics`, `GET /sources/chunks/{id}` | Topic tree; citation detail (snippet-capped) |
| Search | `GET /search?q=&document=&topic=&limit=` | LLM-free |
| Tutor | `POST /tutor/conversations`, `GET /tutor/conversations`, `GET /tutor/conversations/{id}` | |
| | `POST /tutor/conversations/{id}/messages` → `text/event-stream` | events: `retrieval`, `token`, `tool_proposal`, `done{citations, grounding}`, `error` |
| | `POST /tutor/conversations/{id}/tool-proposals/{pid}/confirm` | Executes the agent write action |
| Quizzes | `POST /quizzes` `{kind:"ADAPTIVE", count:30, focus:"WEAKEST", excludeSubjects:[…]}` | Assembles fixed items |
| | `GET /quizzes/{id}`, `PUT /quizzes/{id}/answers/{position}` `{selected:["A","C"]}` | Idempotent |
| | `POST /quizzes/{id}/submit`, `GET /quizzes/{id}/review` | Review shows explanations and sources **only after submit** |
| Exams | `GET /blueprints`, `POST /exams` `{blueprintId}`, then the same item/answer/submit endpoints | Server-side `deadline_at` |
| History | `GET /sessions?kind=EXAM`, `GET /sessions/compare?ids=a,b` | |
| Flashcards | `GET /flashcards/due?limit=200`, `POST /flashcards`, `POST /flashcards/reviews:batch` | Batch is idempotent by client UUID |
| Analytics | `GET /analytics/overview`, `/analytics/topics?window=30d`, `/analytics/activity`, `/recommendations` | |
| Questions | `POST /questions/{id}/report` | |
| Admin | `GET /admin/questions?status=AUTO_VALIDATED`, `POST /admin/questions/{id}/review` | REVIEWER |
| | `POST /admin/generation-jobs`, `GET /admin/generation-jobs`, `GET /admin/ingestion-runs` | ADMIN |
| | `PUT /admin/system/inference {enabled:false}`, `PUT /admin/users/{id}/quota` | Kill switch |
| Ops | `/health/live`, `/health/ready`, `/metrics` | Internal network only. Caddy doesn't route them externally |

---

## 15. Main architectural decisions and trade-offs

| # | Decision | Alternatives | Why | Trade-off accepted |
|---|---|---|---|---|
| D1 | Modular monolith (packages + `import-linter`) | Microservices | One engineer, one deploy, transactional consistency | Python boundaries are convention plus a linter, weaker than Java modules. Keep the linter in CI from day one |
| D2 | Postgres for everything (vectors, FTS, queue, events) | Qdrant/Weaviate, Elasticsearch, Redis, RabbitMQ | ~30k vectors is tiny. One backup, one thing to run | No sparse-vector or BM25-perfect ranking (`ts_rank_cd` is not BM25). Revisit with ParadeDB/pg_search if eval shows FTS is the weak link |
| D3 | **Python everywhere** (API, worker, ingestion, eval) in one `uv` workspace | Java/Spring for online + Python offline | One language and toolchain. Ingestion, API and eval share normalization, models and the retriever, so eval measures production code. The AI ecosystem (Docling, FSRS optimizer, eval libraries, notebooks) is native | Less compile-time safety (offset by Pydantic + strict pyright). A lower CPU ceiling per process, which doesn't matter for an I/O-bound app. Heavy ML deps must stay out of the API image |
| D4 | OpenAI-compatible API to all inference | Ollama-native API, framework provider clients (LangChain etc.) | Swap Ollama ↔ vLLM ↔ llama.cpp ↔ optional commercial model by config | Lose a few provider-specific features |
| D5 | Ollama now, vLLM later if eval justifies | vLLM from day one | Simplicity, CPU fallback, co-hosting embeddings | Lower throughput under concurrency |
| D6 | Expo single codebase incl. web | Expo + Next.js; Flutter | One routing/auth/state stack | Web UX is "app-like", not a website. Some libraries are native-only |
| D7 | Opaque DB tokens, own auth | JWT; Keycloak | Revocable, simple, no extra service | Must implement carefully. Move to OIDC when public |
| D8 | Answer log as source of truth, mastery as projection | Store only aggregates | Swappable algorithms, replayable evaluation | More storage (negligible) |
| D9 | Exams only from approved questions | Generate at runtime | Correctness, latency, works offline from AI | Requires review effort to fill the bank |
| D10 | Coarse deterministic agent tools + confirmation | Fine-grained tools, autonomous chains | Small models are unreliable at chaining. Safety | Less "agentic" flexibility |
| D11 | Postgres job table | Celery/Dramatiq (+ Redis), Procrastinate | Transactional enqueue in the caller's transaction, LLM-aware priority, transparent | ~150 LOC to own |
| D12 | Cloudflare Tunnel + Access | Port forwarding + Let's Encrypt; VPN only | No open ports, free TLS/WAF, Access for admin | Dependency on Cloudflare. SSE through the tunnel must keep bytes flowing (send keep-alive comments every 15 s) |
| D13 | Terraform only for Cloudflare | Terraform the host; Ansible | Host is a single pet box. A bootstrap script is honest | Host config drift. Mitigate with a scripted setup in git |
| D14 | FastAPI + SQLAlchemy 2 (async) + Alembic | Django (+ Ninja), Litestar | Pydantic-native OpenAPI, first-class async streaming, the biggest ecosystem | No free admin site or auth. Write ~300 lines of auth and use the Expo admin screens |
| D15 | Exactly **one `api` process** (+ one worker) | Several uvicorn workers / replicas | In-memory rate limits, LLM semaphores and caches stay globally correct with zero infrastructure | To scale out, first move rate limits and slots into Postgres (advisory locks / counters). That's the documented trigger, not before |

---

## 16. Deployment architecture (Docker Compose)

```mermaid
flowchart TB
    subgraph core["profile: core (always)"]
        cfd[cloudflared] --> caddy[caddy:2<br/>web static + /api proxy]
        caddy --> api[api<br/>FastAPI + uvicorn, 1 process]
        api --> pg[(postgres + pgvector<br/>volume: pgdata)]
        api --> ollama[ollama<br/>GPU reservation<br/>volume: models]
        worker[worker<br/>same image] --> pg
        worker --> ollama
        backup[backup<br/>pg_dump + restic, cron] --> pg
    end
    subgraph rr["profile: rerank"]
        tei[tei: bge-reranker-v2-m3]
    end
    subgraph obs["profile: obs"]
        prom[prometheus] ; graf[grafana] ; loki[loki] ; alloy[alloy]
        nodeexp[node-exporter] ; gpuexp[nvidia-gpu-exporter] ; pgexp[postgres-exporter]
    end
    subgraph jobs["one-off: docker compose run"]
        ingest[ingest: Python + Docling]
        evalr[eval: Python harness]
    end
    api --> tei
```

Condensed `docker-compose.yml` (illustrative):

```yaml
name: reziai
x-restart: &restart { restart: unless-stopped }

services:
  postgres:
    image: pgvector/pgvector:pg17            # pin exact tag in practice
    <<: *restart
    environment:
      POSTGRES_DB: reziai
      POSTGRES_PASSWORD_FILE: /run/secrets/pg_password
    secrets: [pg_password]
    volumes: [pgdata:/var/lib/postgresql/data]
    networks: [app]
    healthcheck: { test: ["CMD-SHELL", "pg_isready -U postgres"], interval: 10s, retries: 5 }
    deploy: { resources: { limits: { memory: 4g, cpus: "2" } } }
    shm_size: 512mb

  ollama:
    image: ollama/ollama:0.x.y
    <<: *restart
    environment:
      OLLAMA_NUM_PARALLEL: "2"
      OLLAMA_MAX_LOADED_MODELS: "2"
      OLLAMA_KEEP_ALIVE: "24h"
    volumes: [models:/root/.ollama]
    networks: [app]
    deploy:
      resources:
        limits: { memory: 16g }
        reservations: { devices: [{ driver: nvidia, count: 1, capabilities: [gpu] }] }

  migrate:
    image: ghcr.io/<you>/reziai-backend:${TAG}
    command: ["alembic", "upgrade", "head"]
    depends_on: { postgres: { condition: service_healthy } }
    secrets: [pg_password, migrator_secrets]
    networks: [app]
    restart: "no"

  api:
    image: ghcr.io/<you>/reziai-backend:${TAG}
    <<: *restart
    command: ["uvicorn", "reziai.main:app", "--host", "0.0.0.0", "--port", "8000",
              "--workers", "1", "--proxy-headers", "--forwarded-allow-ips", "*"]
    depends_on:
      migrate: { condition: service_completed_successfully }   # NOT on ollama
    environment:
      REZIAI_ENV: prod
      REZIAI_INFERENCE_BASE_URL: http://ollama:11434/v1
    secrets: [pg_password, app_secrets]
    networks: [app, edge]
    healthcheck: { test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8000/health/ready')"], interval: 15s }
    deploy: { resources: { limits: { memory: 768m, cpus: "2" } } }

  worker:
    image: ghcr.io/<you>/reziai-backend:${TAG}
    <<: *restart
    command: ["python", "-m", "reziai.worker"]
    depends_on:
      migrate: { condition: service_completed_successfully }
    environment:
      REZIAI_ENV: prod
      REZIAI_INFERENCE_BASE_URL: http://ollama:11434/v1
    secrets: [pg_password, app_secrets]
    networks: [app]
    deploy: { resources: { limits: { memory: 768m, cpus: "1" } } }

  caddy:
    image: caddy:2
    <<: *restart
    volumes: [./infra/caddy/Caddyfile:/etc/caddy/Caddyfile:ro, ./web-dist:/srv:ro]
    networks: [edge]

  cloudflared:
    image: cloudflare/cloudflared:2025.x.y
    <<: *restart
    command: tunnel --no-autoupdate run
    environment: { TUNNEL_TOKEN_FILE: /run/secrets/cf_tunnel }   # or TUNNEL_TOKEN from .env
    secrets: [cf_tunnel]
    networks: [edge]

  backup:
    image: ghcr.io/<you>/reziai-backup:${TAG}   # pg_dump -Fc nightly → restic → B2/ext disk
    <<: *restart
    networks: [app]

  ingest:
    profiles: [tools]
    image: ghcr.io/<you>/reziai-ingest:${TAG}    # separate heavy image (Docling, torch)
    volumes: [./data/pdfs:/data/pdfs:ro, ./data/artifacts:/data/artifacts]
    networks: [app]

networks:
  edge: {}
  app: { internal: true }     # no internet egress; pull models via a temporary non-internal run
volumes: { pgdata: {}, models: {} }
secrets:
  pg_password: { file: ./secrets/pg_password }
  app_secrets: { file: ./secrets/app.env }
  migrator_secrets: { file: ./secrets/migrator.env }
  cf_tunnel: { file: ./secrets/cf_tunnel }
```

**Operations:**

- **Recovery:** `restart: unless-stopped` + healthchecks, and the API starts without Ollama. Set the host's Docker daemon to start on boot.
- **Backups:** nightly `pg_dump -Fc` (the DB will be < 5 GB for a long time) + restic to an external disk **and** off-site, keeping 7 daily, 4 weekly and 6 monthly. **A monthly automated restore test** into a throwaway container runs row-count sanity checks. Back up `data/artifacts` too, because parsing is expensive. Model weights don't need backing up.
- **Deploy:** GitHub Actions builds and tests, then pushes images to GHCR tagged with the git SHA. The server runs `infra/scripts/deploy.sh <sha>` (pull → the one-off `migrate` service runs `alembic upgrade head` → `up -d` for `api` and `worker`). Migrations never run inside app startup, because two processes would race. Keep migrations backward-compatible (expand, then contract) so a brief overlap of old and new code is safe. Trigger it manually over SSH (Tailscale), or with a **self-hosted runner only if the repo is private**. Never put a self-hosted runner on a public repo.
- **Web build:** `expo export -p web` in CI → artifact → `web-dist/`.
- **Mobile:** EAS Build (free tier) or local builds. EAS Update for JS-only updates.

---

## 17. Observability architecture

```mermaid
flowchart LR
    api["api + worker<br/>prometheus_client + structlog JSON<br/>(+ OTel auto-instrumentation later)"] -- /metrics --> prom[Prometheus]
    nodeexp[node-exporter] --> prom
    gpuexp[nvidia-gpu-exporter] --> prom
    pgexp[postgres-exporter] --> prom
    docker[(container stdout)] --> alloy[Grafana Alloy] --> loki[Loki]
    prom --> graf[Grafana]
    loki --> graf
    graf -- alerts --> notify["email / Telegram"]
    api -. "later: OTLP" .-> alloy -. traces .-> tempo["Tempo (optional)"]
```

- **Metrics that matter** (`prometheus_client` counters and histograms; HTTP metrics via `prometheus-fastapi-instrumentator`. The worker exposes its own `/metrics` port):
  - `llm_requests_total{feature,model,outcome}`, `llm_ttft_seconds`, `llm_tokens_total{direction}`, `llm_tokens_per_second`, `llm_queue_depth`, `llm_circuit_state`
  - `retrieval_stage_seconds{stage=embed|sql|rerank}`, `retrieval_mode_total{mode=hybrid|keyword_only}`
  - `jobs_ready`, `jobs_failed_total{type}`, `generation_funnel_total{stage,outcome}`
  - `quiz_submissions_total`, `exam_autosubmits_total`
  - Plus GPU util, VRAM and temperature, disk, and Postgres connections.
- **Ollama has no Prometheus endpoint**, so measure from the gateway (client side). vLLM exposes rich `/metrics` if you switch.
- **Logs:** `structlog` rendering JSON, with a request-scoped `contextvars` binding of `request_id`, `trace_id` and `user_id` (pseudonymous). Route uvicorn's and SQLAlchemy's stdlib logs through the same processor.
- **Tracing (later):** `opentelemetry-instrumentation-fastapi`, `-sqlalchemy` and `-httpx` give you spans for HTTP, SQL and every LLM/embedding/rerank call with almost no code. Export OTLP to Alloy → Tempo. **Don't log prompts or answers.** They already live in the `message` table under access control.
- **Promtail is deprecated.** Use **Grafana Alloy** as the collector. It also accepts OTLP when you add tracing.
- **Per-request AI timings** (`ttft_ms`, `total_ms`, tokens, retrieval mode) are stored on `message`. That gives you 80 % of tracing's value for AI analysis with SQL.
- **Alerts:** backup older than 26 h, disk > 85 %, API 5xx rate, LLM circuit open > 10 min, GPU temperature, job failures.
- **Dashboards** are provisioned from `infra/observability/grafana/` (as code).

---

## 18. Infrastructure resource requirements

| Component | RAM | VRAM | CPU | Disk |
|---|---|---|---|---|
| Postgres | 2–4 GB | — | 1–2 | 5–20 GB |
| api + worker (Python) | ~0.3–0.6 GB each | — | 1–2 | image ~200–300 MB (no torch) |
| Ollama: chat model 8B Q4 / 14B Q4 / 30B-A3B Q4 | 2 GB host | ~6 / ~10 / ~19 GB + KV cache | — | 5–20 GB per model |
| bge-m3 (via Ollama) | — | ~1.2 GB | — | 1.2 GB |
| TEI reranker v2-m3 | 1 GB | ~1.2 GB (or CPU) | 2 on CPU | 1.2 GB |
| Obs stack | ~1.5–2 GB | — | 1 | 10–30 GB (retention 15–30 d) |
| Ingestion (batch only) | 4–8 GB | 2–6 GB if GPU | all | image ~5–8 GB (Docling + torch, CUDA variant if GPU); artifacts ~1–3 GB |

| Tier | Hardware | What you get |
|---|---|---|
| **Minimum** | 8C/32 GB, no GPU | Everything except comfortable chat. 7–8B Q4 at ~3–8 tok/s is usable for overnight generation. Keyword+dense search is fine. Reranking on CPU is ~1–3 s |
| **Recommended** | 8C/32–64 GB, **12–16 GB GPU** (RTX 3060 12 GB / 4060 Ti 16 GB) | 8–14B Q4 chat at ~30–60 tok/s, embeddings + reranker on GPU, 2 parallel requests |
| **Comfortable** | **24 GB GPU** (used RTX 3090) | 30B-A3B MoE or 14B Q8, real concurrency, vLLM becomes worth testing |

Storage: a 1 TB NVMe is plenty. **Recurring costs:** electricity (a GPU box idles at ~60–100 W and draws 300 W+ under load, so check your tariff), a domain (~€10/yr), off-site backup (~€1–2/mo), and Cloudflare free tier. Store fees: Google Play $25 one-time, **Apple Developer $99/yr** (only needed for iOS distribution, so you can postpone it and use web on iPhone meanwhile).

---

## 19. Repository structure (monorepo, `uv` workspace)

```
reziai/
├── pyproject.toml                 # uv workspace root: members = backend, ingestion, eval; shared ruff/pyright config
├── uv.lock                        # one lockfile for all Python packages
├── .importlinter                  # module-boundary contracts
├── backend/                       # package `reziai` → image reziai-backend (api + worker)
│   ├── pyproject.toml
│   ├── src/reziai/
│   │   ├── main.py                # FastAPI app factory, routers, middleware
│   │   ├── worker.py              # job loop entrypoint
│   │   ├── identity/  content/  retrieval/  inference/  tutor/  agent/
│   │   ├── questionbank/  generation/  assessment/  learning/  flashcards/
│   │   ├── analytics/  admin/  jobs/  shared/   # each: api.py (router), service.py (public), models.py, repo.py
│   ├── alembic/                   # migrations for ALL schemas
│   └── tests/                     # unit/ integration/ (testcontainers)
├── ingestion/                     # package `reziai_ingest` → image reziai-ingest (Docling, PyMuPDF, torch)
│   └── src/reziai_ingest/         # parse/normalize/structure/chunk/embed/load; imports reziai.content.normalize
├── eval/                          # package `reziai_eval`: imports reziai.retrieval / reziai.inference directly
│   ├── configs/  notebooks/  reports/ (gitignored results)
│   └── datasets/                  # versioned golden sets (JSONL), small enough for git
├── apps/
│   └── mobile/                    # Expo app (web + iOS + Android)
│       ├── app/                   # Expo Router routes
│       ├── src/features/  src/ui/  src/api/ (generated)  src/offline/
├── prompts/                       # versioned prompt templates (Jinja2), used by backend + eval + notebooks
├── taxonomy/                      # topics.yaml, blueprints/*.yaml, section→topic mapping
├── api-spec/openapi.json          # exported in CI, diffed for breaking changes (oasdiff)
├── infra/
│   ├── compose/                   # docker-compose.yml, .env.example
│   ├── caddy/  observability/  backup/
│   ├── terraform/cloudflare/      # tunnel, DNS, Access apps/policies
│   └── scripts/                   # bootstrap-host.sh, deploy.sh, restore-test.sh
├── docs/
│   ├── architecture.md            # this document
│   └── adr/                       # one file per decision (D1..D15 to start)
├── data/                          # gitignored: pdfs/, artifacts/
└── .github/workflows/             # backend.yml, mobile.yml, ingestion.yml, release.yml
```

---

## 20. Development roadmap

Estimates assume ~8–10 h/week. Each milestone ends with something you use yourself.

```mermaid
gantt
    dateFormat  YYYY-MM-DD
    axisFormat  %b
    section Foundation
    M0 Skeleton, auth, CI, backups        :m0, 2026-12-07, 3w
    section Knowledge
    M1 Ingestion + hybrid search + eval v0 :m1, after m0, 5w
    M2 RAG tutor + gateway + rerank        :m2, after m1, 4w
    section Learning core
    M3 Question bank + generation + review :m3, after m2, 5w
    M4 Practice quizzes + adaptive engine  :m4, after m3, 4w
    M5 Exam simulation                     :m5, after m4, 3w
    M6 Flashcards + FSRS + dashboard       :m6, after m5, 4w
    section Hardening
    M7 Observability, alerts, Cloudflare, quotas :m7, after m6, 2w
    M8 Agent tool calling                  :m8, after m7, 3w
    M9 Public readiness                    :m9, after m8, 4w
```

| M | Scope | Done when |
|---|---|---|
| **M0** | `uv` workspace, ruff/pyright/import-linter in CI, Compose (postgres, migrate, api, worker, caddy, cloudflared), Alembic, auth (register/login/refresh), Expo app shell with login on web + Android, OpenAPI → TS client, CI, **nightly backup + one restore test** | You can log in from your phone through the tunnel, and a restore works |
| **M1** | Ingestion stages 1–6 for **one book first**, taxonomy v0, `/search` with hybrid + FTS fallback, search UI with citations. **Eval: 100-item golden retrieval set**, Recall@k/MRR for dense vs FTS vs hybrid | Hybrid beats both baselines on your golden set, with numbers in a report |
| **M2** | `LlmGateway` (limits, queue, circuit breaker, kill switch, capabilities), tutor with SSE, citations, grounding badge, conversations. Reranker. Faithfulness + citation eval v0 | AI off → app still works. Rerank uplift measured |
| **M3** | Question schema/versioning, manual import, generation jobs with all validators, review UI, reports. Funnel metrics | ~300 approved questions across a few subjects |
| **M4** | Practice quizzes, answer log, EMA mastery, priority scorer, adaptive composition, question spaced repetition | Weak topics shown match your own sense of them |
| **M5** | Blueprints, 200-question timed exam, server deadline, auto-submit, scoring strategy, offline outbox, results comparison | Full mock exam survives airplane mode + app kill |
| **M6** | Flashcards (manual + generated), FSRS, offline review, dashboard charts | Daily-use loop complete |
| **M7** | Obs stack, dashboards, alerts, Cloudflare Access for admin/Grafana via Terraform, `limits` rate limiting + quotas | Alerts fire on simulated failures |
| **M8** | Agent tools, confirmation flow, audit log, tool-call eval set (NL → expected tool + args) | ≥ 90 % correct tool selection on the eval set with your chosen model |
| **M9** | Copyright clearance, GDPR endpoints, OIDC (+ Sign in with Apple), email verification, load test (k6), vLLM vs Ollama benchmark, store releases | You'd let a stranger use it |

**Ingest one book before all three, and get retrieval eval numbers before building the tutor.** Retrieval quality limits everything downstream.

---

## 21. Testing strategy (including AI evaluation)

### 21.1 Conventional tests

| Layer | Tooling | Focus |
|---|---|---|
| Static | `pyright --strict`, `ruff`, **`import-linter`** | Type errors, module boundary violations (core importing `inference`) |
| Unit | `pytest`, **Hypothesis** (property-based) | Scoring (CS/CM edge cases: 0/1/5 marked), EMA, priority scorer, FSRS wiring, composition constraints, citation post-processing, token budgeting |
| Module | `pytest` with the in-process event dispatcher | Event flows (`AnswerSubmitted` → mastery updated in the same transaction, job row enqueued) |
| Integration | **testcontainers-python** (`pgvector/pgvector` image), `httpx.AsyncClient` against the ASGI app, **respx** to mock the OpenAI-compatible API | Hybrid SQL correctness, Alembic upgrade/downgrade, job leasing under concurrency, ownership isolation (user A can't see B) |
| LLM stubs | Fake `LlmGateway` with scripted outputs (including malformed JSON, timeouts, tool calls with bad args) | Degradation paths are deterministic and tested |
| Contract | OpenAPI export + `oasdiff` breaking-change check. Generated TS client compiles. **Schemathesis** fuzzes the API from its own OpenAPI spec | API/client drift, unhandled 500s on odd inputs |
| Frontend | Jest + React Native Testing Library. **Playwright** on the web build | Exam flow, offline outbox, auth |
| Python | pytest with a **synthetic** multi-column PDF fixture (don't commit textbook pages) | Normalization (diacritics, hyphenation), chunk boundaries, page mapping, idempotency |
| Resilience | Scripted chaos: `docker stop ollama`, `docker pause postgres`, `tc` latency | Capabilities flip, outbox drains, no data loss |
| Load (M9) | k6 | p95 of non-AI endpoints, queue behaviour under chat load |

### 21.2 AI evaluation framework

A harness in `eval/` **imports the production packages** (`reziai.retrieval`, `reziai.inference`, `reziai.generation`) and runs them against the same DB and inference servers, so every experiment is a config change on real code. Each run records `config.yaml` + git SHA + dataset version → `eval_run`/`eval_result` (or JSONL + a generated Markdown report). It isn't run per PR (CI has no GPU). It runs on the home server on demand and nightly, with **regression gates** compared against the last accepted baseline.

| Area | Dataset | Metrics |
|---|---|---|
| **Retrieval** | Golden set: 150–300 questions with gold chunk ids. Bootstrap by having an LLM write questions per chunk, then **you hand-verify** and add real student-style queries (no diacritics, abbreviations, typos) | Recall@5/10/50, MRR, nDCG@10. Split by query type (factual, definitional, comparison, table lookup) |
| **Embedding comparison** | Same set | bge-m3 vs e.g. multilingual-e5-large vs a newer candidate (side tables), with and without contextual prefix, chunk size 300/500/800 |
| **Hybrid & rerank** | Same set | Dense / FTS / RRF / RRF+rerank; latency per stage |
| **Answer faithfulness** | 100 tutor questions with reference answers | Claim-level support: split the answer into claims, then judge each claim against cited sources. **% unsupported claims** |
| **Citation correctness** | Same | Cited chunk contains the support (precision); gold chunk is cited (recall) |
| **Abstention / hallucination** | 30–50 questions **not answerable** from the bibliography | Correct "not in the bibliography" rate vs fabricated-citation rate |
| **Question generation** | Every generation batch | Funnel pass rates per stage, **human acceptance rate**, duplicate rate, distribution of error types (wrong key, ambiguous, unsupported option) |
| **Medical factual consistency** | Human-reviewed sample (≥ 50 per model/prompt version) | Reviewer verdicts. Judge–human agreement (Cohen's κ). **If κ is low, the automated judge doesn't gate anything** |
| **Agent** | 100 NL requests → expected tool + args | Tool-selection accuracy, argument exact-match, unsafe-call rate (must be 0) |
| **Performance** | Fixed prompt set at concurrency 1/2/4 | TTFT p50/p95, tokens/s, VRAM peak (nvidia-smi sampling), throughput per model/quant/server |
| **Adaptive** (later) | Replay of your own answer log | Next-answer prediction AUC/log-loss for EMA vs BKT |

Rules of thumb:

- **LLM-as-judge is a measuring instrument that needs calibration.** Report its agreement with your own labels before trusting any number it produces. For occasional offline eval you *may* use a stronger commercial model as the judge, opt-in and budget-capped. Nothing in production depends on it.
- **Ragas or DeepEval** are worth reading for metric definitions. Their defaults assume English and an OpenAI judge, so you'll likely end up with ~300 lines of your own harness, which is fine and more educational.
- Keep the datasets in git, versioned (`retrieval_golden.v3.jsonl`). Changing a dataset is a new version, never an edit in place.

---

## 22. Open questions for you

1. **Which three textbooks and editions?** And are they text PDFs or scans? This drives ingestion effort the most.
2. **What GPU, if any, will the server have?** That determines the model tier and whether vLLM is even relevant.
3. **Do you have past official exam questions** (and the right to use them)? They'd be the best eval and seed set.
4. **Public launch intent:** is it worth contacting the publishers early? The copyright answer may change the product (e.g. no verbatim snippets).
