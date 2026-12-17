"""Local page loading: rendering budget, rotation, page kinds, text layer hygiene."""
import pymupdf
import pytest

from ocr2md.document import (
    BLANK,
    DIGITAL,
    SCANNED,
    RenderOptions,
    load_page,
    page_text,
    running_lines,
    text_is_garbled,
)


@pytest.fixture
def pdf(tmp_path):
    def make(pages):
        path = tmp_path / "doc.pdf"
        doc = pymupdf.open()
        for build in pages:
            build(doc.new_page(width=595, height=842))
        doc.save(path)
        return str(path)
    return make


def text_page(body="The quick brown fox jumps over the lazy dog. " * 6, header="Chapter 4"):
    def build(page):
        page.insert_text((50, 30), header, fontsize=9)
        page.insert_textbox(pymupdf.Rect(50, 100, 545, 700), body, fontsize=11)
        page.insert_text((290, 820), str(page.number + 1), fontsize=9)
    return build


def test_render_respects_pixel_budget(pdf):
    p = load_page(pdf([text_page()]), 0, RenderOptions(max_pixels=1_000_000))
    assert 0.85e6 < p.width * p.height <= 1.01e6
    assert p.mime == "image/jpeg" and p.image[:2] == b"\xff\xd8"


def test_rotated_page_is_rendered_as_displayed(pdf):
    def rotated(page):
        text_page()(page)
        page.set_rotation(90)
    p = load_page(pdf([rotated]), 0, RenderOptions(max_pixels=500_000))
    assert p.width > p.height


def test_digital_page_sends_text_layer(pdf):
    p = load_page(pdf([text_page()]), 0, RenderOptions())
    assert p.kind == DIGITAL and "quick brown fox" in p.text
    assert "Chapter 4" in p.margin


def test_grounding_off_sends_no_text(pdf):
    p = load_page(pdf([text_page()]), 0, RenderOptions(grounding="off"))
    assert p.kind == DIGITAL and p.text == ""


def test_blank_page_is_detected(pdf):
    p = load_page(pdf([lambda page: None]), 0, RenderOptions())
    assert p.kind == BLANK


def test_image_only_page_is_scanned(pdf, tmp_path):
    src = pymupdf.open()
    text_page()(src.new_page(width=595, height=842))
    png = src[0].get_pixmap(dpi=100).tobytes("png")

    def scanned(page):
        page.insert_image(page.rect, stream=png)
    p = load_page(pdf([scanned]), 0, RenderOptions())
    assert p.kind == SCANNED and p.text == ""


def test_running_headers_and_page_numbers_are_removed(pdf):
    path = pdf([text_page() for _ in range(6)])
    doc = pymupdf.open(path)
    running = running_lines(doc)
    assert "chapter #" in running and "#" in running
    text = page_text(doc[2], running)
    assert "Chapter 4" not in text and "quick brown fox" in text


def test_dot_leaders_are_not_garbled():
    toc = "\n".join(f"Table {i}. Device summary . . . . . . . . . . . . . . . . {i}" for i in range(30))
    assert not text_is_garbled(toc)
    assert text_is_garbled("��� abc ��")
