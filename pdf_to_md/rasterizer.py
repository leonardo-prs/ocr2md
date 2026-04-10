import fitz  # pymupdf


def get_page_count(pdf_path: str) -> int:
    doc = fitz.open(pdf_path)
    count = doc.page_count
    doc.close()
    return count


def get_page_image(doc: fitz.Document, page_num: int, dpi: int = 150) -> bytes:
    """Render page (0-based index) to PNG bytes, correcting for rotation."""
    page = doc[page_num]

    # Normalize rotation so content is always upright
    rotation = page.rotation
    if rotation != 0:
        page.set_rotation(0)

    mat = fitz.Matrix(dpi / 72, dpi / 72)
    pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB)

    # Restore original rotation to avoid mutating the document
    if rotation != 0:
        page.set_rotation(rotation)

    return pix.tobytes("png")


def get_page_dimensions(doc: fitz.Document, page_num: int) -> tuple[int, int]:
    """Return (width, height) in points for the page (0-based index)."""
    page = doc[page_num]
    rect = page.rect
    return int(rect.width), int(rect.height)
