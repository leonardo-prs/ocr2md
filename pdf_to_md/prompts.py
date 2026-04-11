"""Prompts for the pdf-to-md converter.

Two prompt families:

1. PDF conversion prompts (SYSTEM_PROMPT / build_prompt)
   Used when converting a PDF page with optional text-layer grounding.
   Covers technical manuals, datasheets, academic papers, textbooks, and
   similar structured documents.

2. OCR prompts (OCR_SYSTEM_PROMPT / build_ocr_prompt)
   Used for generic image OCR without any PDF context.
"""

# ---------------------------------------------------------------------------
# PDF / technical document conversion
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = (
    "You are a precise document converter. "
    "You convert pages from technical manuals, academic papers, textbooks, "
    "datasheets, and similar structured documents into clean, faithful Markdown."
)

_USER_PROMPT_WITH_GROUNDING = """\
Convert this document page to Markdown.

Extracted text layer (use as reference for exact identifiers, values, and \
terminology — may have formatting or layout errors):
<grounding>
{grounding_text}
</grounding>

Instructions:
- Reproduce all content faithfully. Do not summarise, paraphrase, or omit anything.
- Tables: use Markdown tables. Preserve all columns and rows exactly.
- Code, commands, or register/bit-field listings: use fenced code blocks with \
an appropriate language tag (c, python, bash, asm, etc.).
- Section headings: preserve hierarchy using #, ##, ###.
- Mathematical expressions: use LaTeX inline ($...$) or block ($$...$$) notation.
- Landscape pages and rotated content: read in the correct reading direction.
- Figures, diagrams, photos, charts: replace with a descriptive block: \
[FIGURE: <description>].
- Footnotes: preserve at the bottom of the page under a `---` separator.
- Page headers, footers, and page numbers: omit.
- Output only the Markdown. No commentary, no preamble.\
"""

_USER_PROMPT_VISION_ONLY = """\
Convert this document page to Markdown.

Instructions:
- Reproduce all content faithfully. Do not summarise, paraphrase, or omit anything.
- Tables: use Markdown tables. Preserve all columns and rows exactly.
- Code, commands, or register/bit-field listings: use fenced code blocks with \
an appropriate language tag (c, python, bash, asm, etc.).
- Section headings: preserve hierarchy using #, ##, ###.
- Mathematical expressions: use LaTeX inline ($...$) or block ($$...$$) notation.
- Landscape pages and rotated content: read in the correct reading direction.
- Figures, diagrams, photos, charts: replace with a descriptive block: \
[FIGURE: <description>].
- Footnotes: preserve at the bottom of the page under a `---` separator.
- Page headers, footers, and page numbers: omit.
- Output only the Markdown. No commentary, no preamble.\
"""


def build_prompt(grounding_text: str | None) -> str:
    """Return the appropriate user prompt for PDF conversion."""
    if grounding_text:
        return _USER_PROMPT_WITH_GROUNDING.format(grounding_text=grounding_text)
    return _USER_PROMPT_VISION_ONLY


# ---------------------------------------------------------------------------
# Generic image OCR (no PDF context)
# ---------------------------------------------------------------------------

OCR_SYSTEM_PROMPT = (
    "You are a precise document transcription assistant. "
    "You convert images of documents, forms, receipts, notes, slides, or any "
    "text-bearing image into clean, faithful Markdown."
)

_OCR_USER_PROMPT = """\
Convert all content visible in this image to well-structured Markdown.

Instructions:
- Reproduce all text faithfully. Do not summarise, paraphrase, or omit anything.
- Use #, ##, ### for headings if a clear hierarchy is visible.
- Use Markdown tables for tabular or columnar data.
- Use fenced code blocks for code, commands, or preformatted text.
- Mathematical expressions: use LaTeX inline ($...$) or block ($$...$$) notation.
- Use **bold** and *italic* where visually present in the original.
- Figures, diagrams, photos: replace with a descriptive block: [FIGURE: <description>].
- Output only the Markdown. No commentary, no preamble.\
"""


def build_ocr_prompt() -> str:
    """Return the user prompt for generic image OCR."""
    return _OCR_USER_PROMPT
