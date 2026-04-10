import pymupdf4llm
import fitz


def extract_page_markdown(doc: fitz.Document, page_num: int) -> str:
    """Extract raw markdown from the text layer of a page (0-based index).

    Returns empty string if the page has no text layer (e.g. scanned image).
    """
    try:
        result = pymupdf4llm.to_markdown(doc, pages=[page_num])
        return result.strip()
    except Exception:
        return ""
