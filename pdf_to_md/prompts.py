SYSTEM_PROMPT = "You are a precise technical document converter. You convert pages from embedded systems manuals and datasheets to clean, faithful Markdown."

USER_PROMPT_WITH_GROUNDING = """\
You are converting a page from a technical embedded systems manual to Markdown.

Extracted text layer (use as reference for exact register names, bit values, and identifiers — may have formatting errors):
<grounding>
{grounding_text}
</grounding>

Instructions:
- Reproduce all content faithfully. Do not summarize or omit anything.
- Register tables: use Markdown tables with columns for bit field, name, access type, reset value, description.
- Code snippets: use fenced code blocks with appropriate language tag (c, asm, etc).
- Section headings: preserve hierarchy using #, ##, ###.
- Landscape pages and rotated content: read in the correct reading direction.
- Diagrams and figures: replace with a descriptive alt-text block: [FIGURE: <description>].
- Page headers/footers/page numbers: omit.
- Output only the Markdown. No commentary, no preamble.\
"""

USER_PROMPT_VISION_ONLY = """\
You are converting a page from a technical embedded systems manual to Markdown.

Instructions:
- Reproduce all content faithfully. Do not summarize or omit anything.
- Register tables: use Markdown tables with columns for bit field, name, access type, reset value, description.
- Code snippets: use fenced code blocks with appropriate language tag (c, asm, etc).
- Section headings: preserve hierarchy using #, ##, ###.
- Landscape pages and rotated content: read in the correct reading direction.
- Diagrams and figures: replace with a descriptive alt-text block: [FIGURE: <description>].
- Page headers/footers/page numbers: omit.
- Output only the Markdown. No commentary, no preamble.\
"""


def build_prompt(grounding_text: str | None) -> str:
    if grounding_text:
        return USER_PROMPT_WITH_GROUNDING.format(grounding_text=grounding_text)
    return USER_PROMPT_VISION_ONLY
