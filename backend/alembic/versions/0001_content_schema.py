"""content schema: textbooks, sections, chunks, embeddings, active index versions

Revision ID: 0001
Revises:
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

STATEMENTS = [
    "CREATE EXTENSION IF NOT EXISTS vector",
    "CREATE EXTENSION IF NOT EXISTS unaccent",
    "CREATE SCHEMA content",
    # Romanian stemming on unaccented words: users type without diacritics, the books have them.
    "CREATE TEXT SEARCH CONFIGURATION content.ro_unaccent (COPY = pg_catalog.romanian)",
    """ALTER TEXT SEARCH CONFIGURATION content.ro_unaccent
       ALTER MAPPING FOR hword, hword_part, word WITH unaccent, romanian_stem""",
    """CREATE TABLE content.source_document (
        id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        code        text NOT NULL UNIQUE,
        title       text NOT NULL,
        edition     text,
        file_sha256 text NOT NULL,
        page_count  int  NOT NULL,
        created_at  timestamptz NOT NULL DEFAULT now(),
        updated_at  timestamptz NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE content.ingestion_run (
        id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        document_id      bigint NOT NULL REFERENCES content.source_document(id) ON DELETE CASCADE,
        index_version    int    NOT NULL,
        pipeline_version text   NOT NULL,
        config           jsonb  NOT NULL,
        stats            jsonb  NOT NULL,
        created_at       timestamptz NOT NULL DEFAULT now(),
        UNIQUE (document_id, index_version)
    )""",
    """CREATE TABLE content.active_index (
        document_id   bigint PRIMARY KEY REFERENCES content.source_document(id) ON DELETE CASCADE,
        index_version int NOT NULL,
        activated_at  timestamptz NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE content.doc_section (
        id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        document_id   bigint NOT NULL REFERENCES content.source_document(id) ON DELETE CASCADE,
        index_version int    NOT NULL,
        parent_id     bigint REFERENCES content.doc_section(id) ON DELETE CASCADE,
        level         int    NOT NULL,
        ordinal       int    NOT NULL,
        title         text   NOT NULL,
        heading_path  text[] NOT NULL,
        page_start    int    NOT NULL,
        page_end      int    NOT NULL,
        UNIQUE (document_id, index_version, ordinal)
    )""",
    """CREATE TABLE content.chunk (
        id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        document_id   bigint NOT NULL REFERENCES content.source_document(id) ON DELETE CASCADE,
        index_version int    NOT NULL,
        section_id    bigint NOT NULL REFERENCES content.doc_section(id) ON DELETE CASCADE,
        ordinal       int    NOT NULL,
        heading_path  text[] NOT NULL,
        body          text   NOT NULL,
        tsv           tsvector GENERATED ALWAYS AS (to_tsvector('content.ro_unaccent', body)) STORED,
        page_start    int    NOT NULL,
        page_end      int    NOT NULL,
        content_hash  text   NOT NULL,
        UNIQUE (document_id, index_version, ordinal)
    )""",
    "CREATE INDEX chunk_tsv_idx ON content.chunk USING gin (tsv)",
    "CREATE INDEX chunk_content_hash_idx ON content.chunk (content_hash)",
    # Keyed by content hash, not chunk id: unchanged chunks keep their vectors across re-indexes.
    """CREATE TABLE content.chunk_embedding (
        model        text NOT NULL,
        content_hash text NOT NULL,
        embedding    vector(1024) NOT NULL,
        created_at   timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (model, content_hash)
    )""",
]


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP SCHEMA content CASCADE")
