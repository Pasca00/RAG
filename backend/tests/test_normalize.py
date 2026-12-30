from reziai.content.normalize import normalize_query, normalize_text


def test_cedilla_forms_become_comma_below():
    assert normalize_text("Insuficienţa ŞI") == "Insuficiența ȘI"
    assert normalize_text("şi ț") == "și ț"  # combining marks, NFC first


def test_ligatures_soft_hyphens_and_nbsp():
    assert normalize_text("eﬁcient ﬂux ane­mie a b") == "eficient flux anemie a b"


def test_keeps_units_that_nfkc_would_rewrite():
    assert normalize_text("2 mg/m² și 5 µg") == "2 mg/m² și 5 µg"


def test_line_end_hyphenation_is_joined_only_between_lowercase_letters():
    assert normalize_text("diagno-\nsticul") == "diagnosticul"
    assert normalize_text("Tip-\nA") == "Tip- A"


def test_single_newlines_join_paragraph_blank_lines_separate():
    raw = "Prima  linie\n  a doua\n\n\n\nAlt paragraf\r\nfinal "
    assert normalize_text(raw) == "Prima linie a doua\n\nAlt paragraf final"


def test_normalize_query_collapses_whitespace():
    assert normalize_query("  Insuficienţa\n  cardiacă ") == "Insuficiența cardiacă"
