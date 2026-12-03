"""Cell borders that PyMuPDF reports as quads must be usable for OCR (synthetic data only)."""

import pymupdf

from bank_statement_engine.config import EngineConfig
from bank_statement_engine.extractors.pdf_text import DocumentExtractor, _drawing_geometry

# Clockwise from the bottom-left corner, closed explicitly: reported as one "qu" item.
_CELL = b"q 0.8 w 40 600 m 300 600 l 300 630 l 40 630 l 40 600 l h S Q\n"
_TILTED = b"q 0.8 w 100 300 m 200 400 l 100 500 l 0 400 l 100 300 l h S Q\n"


def _pdf(stream: bytes, text: str = "") -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((50, 50), text or " ")
    doc.update_stream(page.get_contents()[0], page.read_contents() + b"\n" + stream)
    return doc.tobytes()


def _page(data: bytes):
    doc = pymupdf.open(stream=data, filetype="pdf")
    return doc, doc[0]


def test_stroked_quad_is_read_as_cell_border_only_when_requested():
    doc, page = _page(_pdf(_CELL))
    assert [i[0] for d in page.get_drawings() for i in d["items"]] == ["qu"]
    assert _drawing_geometry(page) == ([], [])
    separators, rules = _drawing_geometry(page, quad_borders=True)
    assert [round(y) for y in separators] == [162, 192]
    assert len(rules) == 4


def test_tilted_quad_is_not_a_border():
    doc, page = _page(_pdf(_TILTED))
    assert _drawing_geometry(page, quad_borders=True) == ([], [])


def test_pages_with_text_keep_their_existing_geometry():
    config = EngineConfig.from_dict({"ocr": {"mode": "off"}})
    with DocumentExtractor(_pdf(_CELL, "Statement of account"), config) as extractor:
        assert next(extractor.pages()).separators == []
    with DocumentExtractor(_pdf(_CELL), config) as extractor:
        assert len(next(extractor.pages()).separators) == 2
