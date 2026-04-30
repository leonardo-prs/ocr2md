"""Thread-safe PDF rasterisation.

Each function opens its own ``fitz.Document`` so callers can safely
parallelise work across threads without sharing a non-thread-safe object.
"""

import fitz  # pymupdf


def get_page_count(pdf_path: str) -> int:
    doc = fitz.open(pdf_path)
    count = doc.page_count
    doc.close()
    return count


def _render_page(doc: fitz.Document, page_num: int, dpi: int, fmt: str, quality: int) -> bytes:
    """Internal helper; caller must ensure doc is open."""
    page = doc[page_num]

    rotation = page.rotation
    if rotation != 0:
        page.set_rotation(0)

    try:
        mat = fitz.Matrix(dpi / 72, dpi / 72)
        pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB)

        if fmt == "jpeg":
            return pix.tobytes("jpeg", jpg_quality=quality)
        return pix.tobytes("png")
    finally:
        if rotation != 0:
            page.set_rotation(rotation)


def get_page_image(
    pdf_path: str,
    page_num: int,
    dpi: int = 150,
    fmt: str = "jpeg",
    quality: int = 85,
) -> bytes:
    """Render a single PDF page to image bytes.

    Parameters
    ----------
    pdf_path:
        Path to the PDF file.  A new ``fitz.Document`` is opened here so
        this call is fully thread-safe.
    page_num:
        0-based page index.
    dpi:
        Resolution for rasterisation.
    fmt:
        ``"png"`` or ``"jpeg"``.
    quality:
        JPEG quality (1-100), ignored for PNG.
    """
    doc = fitz.open(pdf_path)
    try:
        return _render_page(doc, page_num, dpi, fmt, quality)
    finally:
        doc.close()


def get_page_dimensions(pdf_path: str, page_num: int) -> tuple[int, int]:
    """Return (width, height) in points for the page (0-based index)."""
    doc = fitz.open(pdf_path)
    try:
        page = doc[page_num]
        rect = page.rect
        return int(rect.width), int(rect.height)
    finally:
        doc.close()
