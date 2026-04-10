import re
from .models import PageResult


def assemble(results: list[PageResult], toc: bool = False) -> str:
    """Concatenate page results into a single Markdown document."""
    parts: list[str] = []

    for result in sorted(results, key=lambda r: r.page_num):
        parts.append(f"<!-- page {result.page_num} -->")
        parts.append(result.content)

    combined = "\n\n---\n\n".join(parts)

    # Collapse 3+ consecutive blank lines to 2
    combined = re.sub(r"\n{3,}", "\n\n", combined)

    if toc:
        toc_block = _build_toc(combined)
        if toc_block:
            combined = toc_block + "\n\n---\n\n" + combined

    return combined


def _build_toc(content: str) -> str:
    lines = content.splitlines()
    entries: list[str] = []

    for line in lines:
        m = re.match(r"^(#{1,3})\s+(.+)", line)
        if not m:
            continue
        level = len(m.group(1))
        title = m.group(2).strip()
        anchor = _to_anchor(title)
        indent = "  " * (level - 1)
        entries.append(f"{indent}- [{title}](#{anchor})")

    if not entries:
        return ""

    return "## Table of Contents\n\n" + "\n".join(entries)


def _to_anchor(title: str) -> str:
    anchor = title.lower()
    anchor = re.sub(r"[^\w\s-]", "", anchor)
    anchor = re.sub(r"[\s]+", "-", anchor)
    return anchor
