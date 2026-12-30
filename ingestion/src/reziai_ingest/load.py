"""Stage 3: embed what's new, write a new index version, verify it, switch to it atomically.

- Embeddings are keyed by content hash and committed per batch, so a crashed run resumes and
  re-indexing only embeds chunks whose text (or heading path) actually changed.
- Sections/chunks of the new version and the switch of content.active_index happen in one
  transaction: search sees either the old version or the complete new one, never half of it.

shortcut: old index versions and orphaned embeddings are kept; add a cleanup job when disk matters.
"""

import json
import logging
from dataclasses import asdict, dataclass
from itertools import batched

from sqlalchemy import Engine
from sqlalchemy import text as sql

from reziai.inference.embeddings import Embedder, to_pgvector
from reziai_ingest.chunk import MAX_CHARS, OVERLAP_CHARS, TARGET_CHARS
from reziai_ingest.models import ChunkedDocument

log = logging.getLogger(__name__)

PIPELINE_VERSION = "0.1.0"


class LoadError(RuntimeError):
    pass


@dataclass(frozen=True)
class LoadStats:
    document_id: int
    index_version: int
    sections: int
    chunks: int
    embedded: int
    reused_embeddings: int


def load_document(
    engine: Engine,
    doc: ChunkedDocument,
    *,
    code: str,
    embedder: Embedder,
    edition: str | None = None,
    batch_size: int = 32,
) -> LoadStats:
    if not doc.chunks:
        raise LoadError(f"{code}: no chunks to load")

    inputs = {c.content_hash: c.embed_input for c in doc.chunks}
    with engine.connect() as conn:
        have = set(
            conn.execute(
                sql(
                    "SELECT content_hash FROM content.chunk_embedding "
                    "WHERE model = :model AND content_hash = ANY(:hashes)"
                ),
                {"model": embedder.model, "hashes": list(inputs)},
            ).scalars()
        )
    missing = [h for h in inputs if h not in have]
    log.info("%s: %d unique chunks, %d need embedding", code, len(inputs), len(missing))

    done = 0
    for batch in batched(missing, batch_size):
        vectors = embedder.embed([inputs[h] for h in batch])
        with engine.begin() as conn:
            conn.execute(
                sql(
                    "INSERT INTO content.chunk_embedding (model, content_hash, embedding) "
                    "VALUES (:model, :hash, CAST(:embedding AS vector)) ON CONFLICT DO NOTHING"
                ),
                [
                    {"model": embedder.model, "hash": h, "embedding": to_pgvector(v)}
                    for h, v in zip(batch, vectors, strict=True)
                ],
            )
        done += len(batch)
        log.info("%s: embedded %d/%d", code, done, len(missing))

    with engine.begin() as conn:
        document_id = conn.execute(
            sql(
                """INSERT INTO content.source_document (code, title, edition, file_sha256, page_count)
                   VALUES (:code, :title, :edition, :sha, :pages)
                   ON CONFLICT (code) DO UPDATE SET title = EXCLUDED.title,
                       edition = EXCLUDED.edition, file_sha256 = EXCLUDED.file_sha256,
                       page_count = EXCLUDED.page_count, updated_at = now()
                   RETURNING id"""
            ),
            {
                "code": code,
                "title": doc.title,
                "edition": edition,
                "sha": doc.file_sha256,
                "pages": doc.page_count,
            },
        ).scalar_one()  # the upsert also row-locks the document: concurrent loads serialize
        version = conn.execute(
            sql(
                "SELECT coalesce(max(index_version), 0) + 1 FROM content.ingestion_run "
                "WHERE document_id = :d"
            ),
            {"d": document_id},
        ).scalar_one()

        section_ids: dict[int, int] = {}
        for s in doc.sections:
            section_ids[s.key] = conn.execute(
                sql(
                    """INSERT INTO content.doc_section (document_id, index_version, parent_id,
                           level, ordinal, title, heading_path, page_start, page_end)
                       VALUES (:d, :v, :parent, :level, :ordinal, :title, :path, :ps, :pe)
                       RETURNING id"""
                ),
                {
                    "d": document_id,
                    "v": version,
                    "parent": section_ids.get(s.parent_key) if s.parent_key is not None else None,
                    "level": s.level,
                    "ordinal": s.key,
                    "title": s.title,
                    "path": s.heading_path,
                    "ps": s.page_start,
                    "pe": s.page_end,
                },
            ).scalar_one()

        conn.execute(
            sql(
                """INSERT INTO content.chunk (document_id, index_version, section_id, ordinal,
                       heading_path, body, page_start, page_end, content_hash)
                   VALUES (:d, :v, :section, :ordinal, :path, :body, :ps, :pe, :hash)"""
            ),
            [
                {
                    "d": document_id,
                    "v": version,
                    "section": section_ids[c.section_key],
                    "ordinal": c.ordinal,
                    "path": c.heading_path,
                    "body": c.text,
                    "ps": c.page_start,
                    "pe": c.page_end,
                    "hash": c.content_hash,
                }
                for c in doc.chunks
            ],
        )

        unembedded = conn.execute(
            sql(
                """SELECT count(*) FROM content.chunk c
                   WHERE c.document_id = :d AND c.index_version = :v AND NOT EXISTS (
                       SELECT 1 FROM content.chunk_embedding e
                       WHERE e.content_hash = c.content_hash AND e.model = :model)"""
            ),
            {"d": document_id, "v": version, "model": embedder.model},
        ).scalar_one()
        if unembedded:
            raise LoadError(f"{code}: {unembedded} chunks have no embedding; not activating")

        stats = LoadStats(
            document_id=document_id,
            index_version=version,
            sections=len(doc.sections),
            chunks=len(doc.chunks),
            embedded=len(missing),
            reused_embeddings=len(inputs) - len(missing),
        )
        config = {
            "embedding_model": embedder.model,
            "target_chars": TARGET_CHARS,
            "max_chars": MAX_CHARS,
            "overlap_chars": OVERLAP_CHARS,
        }
        conn.execute(
            sql(
                """INSERT INTO content.ingestion_run
                       (document_id, index_version, pipeline_version, config, stats)
                   VALUES (:d, :v, :pv, CAST(:config AS jsonb), CAST(:stats AS jsonb))"""
            ),
            {
                "d": document_id,
                "v": version,
                "pv": PIPELINE_VERSION,
                "config": json.dumps(config),
                "stats": json.dumps(asdict(stats)),
            },
        )
        conn.execute(
            sql(
                """INSERT INTO content.active_index (document_id, index_version)
                   VALUES (:d, :v)
                   ON CONFLICT (document_id) DO UPDATE
                   SET index_version = EXCLUDED.index_version, activated_at = now()"""
            ),
            {"d": document_id, "v": version},
        )
    log.info("%s: activated index version %d", code, version)
    return stats
