"""Text normalization shared by ingestion (index time) and retrieval (query time).

Both sides must use the same functions, or the two vocabularies drift apart.
"""

import re
import unicodedata

_CHAR_MAP = str.maketrans(
    {
        # Romanian PDFs often use the legacy cedilla forms; the correct letters have a comma below.
        "ş": "ș",
        "Ş": "Ș",
        "ţ": "ț",
        "Ţ": "Ț",
        # Typographic ligatures. Not NFKC: that would also rewrite "m²" and "µ".
        "ﬁ": "fi",
        "ﬂ": "fl",
        "ﬀ": "ff",
        "ﬃ": "ffi",
        "ﬄ": "ffl",
        "­": None,  # soft hyphen
        " ": " ",  # no-break space
    }
)

_LOWER = "a-zăâîșț"
# shortcut: also joins a real compound split at a line end ("anti-\ninflamator"); harmless for search.
_HYPHEN_BREAK = re.compile(rf"(?<=[{_LOWER}])-\n(?=[{_LOWER}])")
_SINGLE_NEWLINE = re.compile(r"(?<!\n)\n(?!\n)")
_SPACES = re.compile(r"[ \t\f\v]+")
_SPACE_AROUND_NEWLINE = re.compile(r" *\n *")
_BLANK_LINES = re.compile(r"\n{3,}")


def normalize_chars(text: str) -> str:
    return unicodedata.normalize("NFC", text).translate(_CHAR_MAP)


def normalize_text(text: str) -> str:
    """Normalize extracted text. Paragraphs stay separated by one blank line; line breaks
    inside a paragraph become spaces."""
    text = normalize_chars(text).replace("\r\n", "\n").replace("\r", "\n")
    text = _SPACES.sub(" ", text)
    text = _SPACE_AROUND_NEWLINE.sub("\n", text)
    text = _HYPHEN_BREAK.sub("", text)
    text = _SINGLE_NEWLINE.sub(" ", text)
    text = _BLANK_LINES.sub("\n\n", text)
    return text.strip()


def normalize_query(text: str) -> str:
    """Normalize a single-line string: user queries, titles, headings."""
    return " ".join(normalize_chars(text).split())
