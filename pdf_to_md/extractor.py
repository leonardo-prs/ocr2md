"""Lazy text-layer extraction.

``pymupdf4llm`` is imported on first use so that vision-only workflows
do not pay its import cost or require it to be installed.
"""


def extract_page_markdown(pdf_path: str, page_num: int) -> str:
    """Extract raw markdown from the text layer of a page (0-based index).

    Returns empty string if the page has no text layer (e.g. scanned image).
    """
    try:
        import pymupdf4llm  # lazy — only when grounding is enabled
        import fitz

        doc = fitz.open(pdf_path)
        try:
            result = pymupdf4llm.to_markdown(doc, pages=[page_num])
            return result.strip()
        finally:
            doc.close()
    except Exception:
        return ""
