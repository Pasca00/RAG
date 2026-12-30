import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str
    embeddings_base_url: str
    embedding_model: str
    reranker_url: str | None


def load_settings() -> Settings:
    env = os.environ.get
    return Settings(
        database_url=env(
            "REZIAI_DATABASE_URL", "postgresql+psycopg://reziai:reziai@localhost:5432/reziai"
        ),
        embeddings_base_url=env("REZIAI_EMBEDDINGS_BASE_URL", "http://localhost:11434/v1"),
        embedding_model=env("REZIAI_EMBEDDING_MODEL", "bge-m3"),
        reranker_url=env("REZIAI_RERANKER_URL") or None,
    )
