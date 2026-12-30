"""Stage 2: page texts -> sections (from the PDF outline) -> section-bounded chunks.

All pages are joined into one "stream" string; sections and chunks are spans of it, which is
how every chunk keeps an exact page range. Chunks never cross a section boundary.
"""

import hashlib
import re
from bisect import bisect_right
from collections.abc import Iterator

from reziai_ingest.models import Chunk, ChunkedDocument, ParsedDocument, Section

TARGET_CHARS = 1800  # ~450 bge-m3 tokens of Romanian prose
MAX_CHARS = 2400  # a single paragraph/sentence longer than this is split
OVERLAP_CHARS = 250  # a chunk re-starts at a sentence boundary up to this far back
PAGE_SEPARATOR = "\n\n"

_PARAGRAPH = re.compile(r"[^\n]+")
_BREAK = re.compile(r"(?<=[.!?])\s+(?=[A-ZĂÂÎȘȚ0-9(„\"])|\n\n")


def build_stream(pages: list[str]) -> tuple[str, list[int]]:
    """Join pages; return the stream and the start offset of each page."""
    offsets, pos = [], 0
    for page in pages:
        offsets.append(pos)
        pos += len(page) + len(PAGE_SEPARATOR)
    return PAGE_SEPARATOR.join(pages), offsets


def page_at(offsets: list[int], pos: int) -> int:
    """1-based page number containing stream position `pos`."""
    return bisect_right(offsets, pos)


def _title_pattern(title: str) -> re.Pattern[str]:
    return re.compile(r"\s+".join(map(re.escape, title.split())), re.IGNORECASE)


def build_sections(doc: ParsedDocument, stream: str, offsets: list[int]) -> list[Section]:
    if not stream.strip():
        return []
    if not doc.toc:
        return [Section(0, None, 1, doc.title, [], 0, len(stream), 1, max(doc.page_count, 1))]

    # Locate each heading on its page (or the next one): sections start mid-page in real books.
    marks: list[tuple[int, int]] = []  # (heading start, body start)
    cursor = 0
    for entry in doc.toc:
        page_idx = min(max(entry.page, 1), len(offsets)) - 1
        lo = max(cursor, offsets[page_idx])
        hi = offsets[page_idx + 2] if page_idx + 2 < len(offsets) else len(stream)
        m = _title_pattern(entry.title).search(stream, lo, hi) if lo < hi else None
        marks.append((m.start(), m.end()) if m else (lo, lo))
        cursor = marks[-1][1]

    # Text before the first heading (cover, preface, the TOC pages) is dropped on purpose.
    sections: list[Section] = []
    stack: list[tuple[int, int, str]] = []  # (level, key, title) of open ancestors
    for key, (entry, (start, body)) in enumerate(zip(doc.toc, marks, strict=True)):
        end = max(marks[key + 1][0], body) if key + 1 < len(marks) else len(stream)
        while stack and stack[-1][0] >= entry.level:
            stack.pop()
        sections.append(
            Section(
                key=key,
                parent_key=stack[-1][1] if stack else None,
                level=entry.level,
                title=entry.title,
                heading_path=[t for _, _, t in stack] + [entry.title],
                start=body,
                end=end,
                page_start=page_at(offsets, start),
                page_end=page_at(offsets, max(end - 1, start)),
            )
        )
        stack.append((entry.level, key, entry.title))
    return sections


def _hard_split(stream: str, s: int, e: int) -> Iterator[tuple[int, int]]:
    while e - s > MAX_CHARS:
        cut = stream.rfind(" ", s + 1, s + MAX_CHARS)
        if cut == -1:
            cut = s + MAX_CHARS
        yield s, cut
        s = cut + 1 if stream[cut] == " " else cut
    if e > s:
        yield s, e


def _atoms(stream: str, start: int, end: int) -> Iterator[tuple[int, int]]:
    """Paragraph spans; paragraphs over MAX_CHARS are split into sentences, then at spaces."""
    for p in _PARAGRAPH.finditer(stream, start, end):
        ps, pe = p.span()
        if not stream[ps:pe].strip():
            continue
        if pe - ps <= MAX_CHARS:
            yield ps, pe
            continue
        s = ps
        for m in _BREAK.finditer(stream, ps, pe):
            yield from _hard_split(stream, s, m.start())
            s = m.end()
        yield from _hard_split(stream, s, pe)


def chunk_spans(stream: str, start: int, end: int) -> list[tuple[int, int]]:
    atoms = list(_atoms(stream, start, end))
    packed: list[tuple[int, int]] = []
    i = 0
    while i < len(atoms):
        s, e = atoms[i]
        i += 1
        while i < len(atoms) and atoms[i][1] - s <= TARGET_CHARS:
            e = atoms[i][1]
            i += 1
        packed.append((s, e))

    spans = []
    for k, (s, e) in enumerate(packed):
        if k:
            # Overlap: start at the earliest sentence boundary within OVERLAP_CHARS back.
            m = _BREAK.search(stream, max(packed[k - 1][0], s - OVERLAP_CHARS), s)
            if m and m.end() < s:
                s = m.end()
        spans.append((s, e))
    return spans


def chunk_document(doc: ParsedDocument) -> ChunkedDocument:
    stream, offsets = build_stream(doc.pages)
    sections = build_sections(doc, stream, offsets)
    chunks: list[Chunk] = []
    for section in sections:
        prefix = " > ".join([doc.title, *section.heading_path])
        for s, e in chunk_spans(stream, section.start, section.end):
            body = stream[s:e].strip()
            embed_input = f"{prefix}\n\n{body}"
            chunks.append(
                Chunk(
                    section_key=section.key,
                    ordinal=len(chunks),
                    heading_path=section.heading_path,
                    text=body,
                    page_start=page_at(offsets, s),
                    page_end=page_at(offsets, e - 1),
                    embed_input=embed_input,
                    content_hash=hashlib.sha256(embed_input.encode("utf-8")).hexdigest(),
                )
            )
    return ChunkedDocument(
        title=doc.title,
        file_sha256=doc.file_sha256,
        page_count=doc.page_count,
        sections=sections,
        chunks=chunks,
    )
