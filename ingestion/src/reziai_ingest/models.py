"""Stage artifacts. Each stage writes one of these as JSON so a run can restart from any stage."""

import json
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class TocEntry:
    level: int
    title: str
    page: int  # 1-based PDF page


@dataclass
class ParsedDocument:
    title: str
    file_sha256: str
    page_count: int
    toc: list[TocEntry]
    pages: list[str]  # normalized text of page i+1


@dataclass
class Section:
    key: int
    parent_key: int | None
    level: int
    title: str
    heading_path: list[str]
    start: int  # body span in the document stream (heading text excluded)
    end: int
    page_start: int
    page_end: int


@dataclass
class Chunk:
    section_key: int
    ordinal: int
    heading_path: list[str]
    text: str
    page_start: int
    page_end: int
    embed_input: str  # "Book > Chapter > Section\n\ntext"
    content_hash: str  # sha256(embed_input)


@dataclass
class ChunkedDocument:
    title: str
    file_sha256: str
    page_count: int
    sections: list[Section]
    chunks: list[Chunk]


def save_json(artifact: ParsedDocument | ChunkedDocument, path: Path) -> None:
    path.write_text(json.dumps(asdict(artifact), ensure_ascii=False), encoding="utf-8")


def load_parsed(path: Path) -> ParsedDocument:
    data = json.loads(path.read_text(encoding="utf-8"))
    data["toc"] = [TocEntry(**t) for t in data["toc"]]
    return ParsedDocument(**data)


def load_chunked(path: Path) -> ChunkedDocument:
    data = json.loads(path.read_text(encoding="utf-8"))
    data["sections"] = [Section(**s) for s in data["sections"]]
    data["chunks"] = [Chunk(**c) for c in data["chunks"]]
    return ChunkedDocument(**data)
