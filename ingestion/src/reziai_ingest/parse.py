"""Stage 1: PDF -> normalized page texts + outline (TOC), with running headers/footers removed.

shortcut: PyMuPDF text blocks in content-stream order. That's right for most typeset books;
switch to Docling if a book has complex multi-column layouts or tables that matter.
"""

import hashlib
import logging
import re
from collections import Counter
from pathlib import Path

import pymupdf

from reziai.content.normalize import normalize_query, normalize_text
from reziai_ingest.models import ParsedDocument, TocEntry

log = logging.getLogger(__name__)

RUNNING_LINE_MIN_SHARE = 0.3  # a first/last block repeated on >=30% of pages is a header/footer


def _running_key(block: str) -> str:
    return re.sub(r"\d+", "#", " ".join(block.lower().split()))


def strip_running_lines(pages: list[list[str]]) -> list[list[str]]:
    """Drop the first/last block of each page if it repeats across pages (digits ignored,
    so "Pagina 12" matches "Pagina 13") or is just a page number."""
    counts: Counter[str] = Counter()
    for blocks in pages:
        counts.update({_running_key(b) for b in blocks[:1] + blocks[-1:]})
    threshold = max(3, RUNNING_LINE_MIN_SHARE * len(pages))
    running = {key for key, n in counts.items() if n >= threshold} | {"#"}

    out = []
    for blocks in pages:
        blocks = list(blocks)
        if blocks and _running_key(blocks[0]) in running:
            blocks.pop(0)
        if blocks and _running_key(blocks[-1]) in running:
            blocks.pop()
        out.append(blocks)
    return out


def parse_pdf(path: Path, title: str | None = None) -> ParsedDocument:
    with path.open("rb") as f:
        sha256 = hashlib.file_digest(f, "sha256").hexdigest()
    with pymupdf.open(path) as doc:
        page_blocks = [
            [b[4].strip() for b in page.get_text("blocks") if b[6] == 0 and b[4].strip()]
            for page in doc
        ]
        toc = [
            TocEntry(level=level, title=normalize_query(t), page=page)
            for level, t, page in doc.get_toc(simple=True)
            if page >= 1 and t.strip()
        ]
        meta_title = (doc.metadata or {}).get("title") or ""

    pages = [normalize_text("\n\n".join(b)) for b in strip_running_lines(page_blocks)]
    empty = sum(1 for p in pages if not p)
    if pages and empty / len(pages) > 0.05:
        log.warning("%s: %d/%d pages have no text layer (scanned? needs OCR)", path, empty, len(pages))
    if not toc:
        log.warning("%s: PDF has no outline; the whole book becomes one section", path)
    return ParsedDocument(
        title=normalize_query(title or meta_title or path.stem),
        file_sha256=sha256,
        page_count=len(pages),
        toc=toc,
        pages=pages,
    )
