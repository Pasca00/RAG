from reziai_ingest.chunk import (
    MAX_CHARS,
    OVERLAP_CHARS,
    build_sections,
    build_stream,
    chunk_document,
    chunk_spans,
)
from reziai_ingest.models import ParsedDocument, TocEntry


def _doc(pages: list[str], toc: list[TocEntry]) -> ParsedDocument:
    return ParsedDocument("Manual", "sha", len(pages), toc, pages)


TOC = [
    TocEntry(1, "Cardiologie", 1),
    TocEntry(2, "Insuficiența cardiacă", 1),
    TocEntry(2, "Hipertensiunea arterială", 2),
    TocEntry(1, "Nefrologie", 3),
]
PAGES = [
    "Prefață care trebuie ignorată.\n\nCardiologie\n\nIntro cardio.\n\nInsuficiența\ncardiacă e mai jos? Nu: "
    "INSUFICIENȚA CARDIACĂ\n\nDefiniție IC.",
    "Continuare IC pe pagina 2.\n\nHipertensiunea arterială\n\nDefiniție HTA.",
    "Nefrologie\n\nRinichiul.",
]


def test_sections_split_mid_page_with_heading_paths_and_pages():
    doc = _doc(PAGES, TOC)
    stream, offsets = build_stream(doc.pages)
    sections = build_sections(doc, stream, offsets)

    assert [s.heading_path for s in sections] == [
        ["Cardiologie"],
        ["Cardiologie", "Insuficiența cardiacă"],
        ["Cardiologie", "Hipertensiunea arterială"],
        ["Nefrologie"],
    ]
    assert [s.parent_key for s in sections] == [None, 0, 0, None]
    body = lambda s: stream[s.start : s.end].strip()
    assert body(sections[0]) == "Intro cardio."
    # first case-insensitive, whitespace-tolerant match after "Cardiologie" (the line-broken one)
    assert body(sections[1]).startswith("e mai jos?")
    assert body(sections[1]).endswith("Continuare IC pe pagina 2.")
    assert (sections[1].page_start, sections[1].page_end) == (1, 2)
    assert body(sections[2]) == "Definiție HTA."
    assert (sections[3].page_start, sections[3].page_end) == (3, 3)
    assert "Prefață" not in "".join(body(s) for s in sections)


def test_heading_not_found_starts_section_at_its_page():
    doc = _doc(["Alpha text.", "Beta text."], [TocEntry(1, "A", 1), TocEntry(1, "Missing title", 2)])
    stream, offsets = build_stream(doc.pages)
    sections = build_sections(doc, stream, offsets)
    assert stream[sections[1].start : sections[1].end] == "Beta text."


def test_no_outline_means_one_section_and_empty_doc_means_none():
    doc = _doc(["Unu.", "Doi."], [])
    chunked = chunk_document(doc)
    assert len(chunked.sections) == 1 and chunked.sections[0].heading_path == []
    assert chunked.chunks[0].text == "Unu.\n\nDoi." and chunked.chunks[0].page_end == 2
    assert chunk_document(_doc(["", ""], TOC)).chunks == []


def _long_section_text(paragraphs: int) -> str:
    sentence = "Pacientul prezintă dispnee de efort și ortopnee progresivă. "
    return "\n\n".join((sentence * 5).strip() for _ in range(paragraphs))


def test_chunks_stay_bounded_cover_everything_and_overlap():
    stream = "XX\n\n" + _long_section_text(40) + "\n\nYY"
    start, end = 4, len(stream) - 4
    spans = chunk_spans(stream, start, end)

    assert len(spans) > 3
    assert all(start <= s < e <= end for s, e in spans)
    assert all(e - s <= MAX_CHARS + OVERLAP_CHARS for s, e in spans)
    assert spans[0][0] == start and spans[-1][1] == end
    for (_, prev_end), (s, _) in zip(spans, spans[1:]):
        assert s < prev_end  # overlap
        assert prev_end - s <= OVERLAP_CHARS
        assert stream[s - 1] in " \n"  # starts at a sentence boundary


def test_giant_paragraph_without_punctuation_is_hard_split():
    stream = " ".join(["cuvant"] * 2000)
    spans = chunk_spans(stream, 0, len(stream))
    assert len(spans) > 1
    assert all(e - s <= MAX_CHARS + OVERLAP_CHARS for s, e in spans)


def test_chunk_pages_hash_and_prefix():
    pages = [_long_section_text(6), _long_section_text(6)]
    doc = _doc(pages, [])
    chunks = chunk_document(doc).chunks
    assert chunks[0].page_start == 1
    assert chunks[-1].page_end == 2
    assert any(c.page_start == 1 and c.page_end == 2 for c in chunks)
    assert chunks[0].embed_input.startswith("Manual\n\n")
    again = chunk_document(doc).chunks
    assert [c.content_hash for c in again] == [c.content_hash for c in chunks]

    retitled = chunk_document(ParsedDocument("Alt manual", "sha", 2, [], pages)).chunks
    assert retitled[0].content_hash != chunks[0].content_hash  # prefix is part of the hash
