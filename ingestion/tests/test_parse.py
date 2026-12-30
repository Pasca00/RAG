from pathlib import Path

import pymupdf

from reziai_ingest.parse import parse_pdf, strip_running_lines


def test_strip_running_lines_removes_headers_footers_and_page_numbers():
    pages = [
        ["Manual de medicina - Capitolul 1", f"Corp pagina {i}", str(i)] for i in range(1, 6)
    ]
    pages[2] = ["Manual de medicina - Capitolul 1", "Corp pagina 3", "Nota de subsol unica"]
    out = strip_running_lines(pages)
    assert out[0] == ["Corp pagina 1"]
    assert out[2] == ["Corp pagina 3", "Nota de subsol unica"]


def _make_pdf(path: Path) -> None:
    doc = pymupdf.open()
    bodies = [
        "Cardiologie\n\nIntroducere in bolile cardiovasculare.",
        "Insuficienta cardiaca\n\nSindrom clinic cu dispnee si edeme.",
        "Hipertensiunea arteriala\n\nValori peste 140/90 mmHg.",
    ]
    for number, body in enumerate(bodies, start=1):
        page = doc.new_page()
        page.insert_text((72, 40), "Manual de medicina interna")
        page.insert_textbox(pymupdf.Rect(72, 120, 520, 400), body, fontsize=11)
        page.insert_text((290, 810), str(number))
    doc.set_toc([[1, "Cardiologie", 1], [2, "Insuficienta cardiaca", 2], [2, "Hipertensiunea arteriala", 3]])
    doc.set_metadata({"title": "Manual de medicina interna"})
    doc.save(path)


def test_parse_pdf_extracts_pages_toc_and_drops_running_lines(tmp_path: Path):
    pdf = tmp_path / "book.pdf"
    _make_pdf(pdf)
    parsed = parse_pdf(pdf)

    assert parsed.title == "Manual de medicina interna"
    assert parsed.page_count == 3
    assert [(t.level, t.title, t.page) for t in parsed.toc] == [
        (1, "Cardiologie", 1),
        (2, "Insuficienta cardiaca", 2),
        (2, "Hipertensiunea arteriala", 3),
    ]
    assert "Sindrom clinic cu dispnee si edeme." in parsed.pages[1]
    assert all("Manual de medicina" not in p for p in parsed.pages)
    assert not parsed.pages[0].rstrip().endswith("1")
    assert len(parsed.file_sha256) == 64
