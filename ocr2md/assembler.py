"""Join page transcriptions into one Markdown document.

Pages are transcribed independently, so a paragraph or a table that runs over a
page break arrives in two pieces. ``assemble`` repairs the two common cases:

- a paragraph cut mid-sentence (and a word hyphenated across the break) is
  joined back into one paragraph;
- a table continued on the next page is merged into one table, dropping the
  header row when the page repeated it.

The page marker of the second page then moves just after the joined block, so
``<!-- page N -->`` still tells where each page's own content starts.
"""

import re

from .models import PageResult

_SENTENCE_END = re.compile(r"[.!?:;…)\]\"'»”]\s*$")
_BLOCK_START = re.compile(r"^(#|\||>|```|\$\$|[-*+]\s|\d+[.)]\s|<!--|!\[|\[DIAGRAM)")
_TABLE_SEP = re.compile(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _split_blocks(text: str) -> list[str]:
    """Blocks separated by blank lines; a fenced code block stays one block."""
    blocks: list[str] = []
    current: list[str] = []
    fence = ""
    for line in text.strip().splitlines():
        stripped = line.strip()
        if fence:
            current.append(line)
            if stripped.startswith(fence):
                fence = ""
            continue
        if stripped.startswith(("```", "~~~")):
            fence = stripped[:3]
            current.append(line)
            continue
        if not stripped:
            if current:
                blocks.append("\n".join(current))
                current = []
            continue
        current.append(line)
    if current:
        blocks.append("\n".join(current))
    return blocks


def _is_table(block: str) -> bool:
    lines = block.strip().splitlines()
    return len(lines) >= 2 and all(ln.strip().startswith("|") for ln in lines)


def _cols(row: str) -> int:
    return len(re.findall(r"(?<!\\)\|", row.strip().strip("|"))) + 1


def _is_plain_paragraph(block: str) -> bool:
    first = block.lstrip().splitlines()[0] if block.strip() else ""
    return bool(first) and not _BLOCK_START.match(first.lstrip())


def _join_paragraphs(prev: str, nxt: str) -> str | None:
    """Joined paragraph if ``prev`` stops mid-sentence and ``nxt`` continues it."""
    if not (_is_plain_paragraph(prev) and _is_plain_paragraph(nxt)):
        return None
    tail, head = prev.rstrip(), nxt.lstrip()
    if _SENTENCE_END.search(tail):
        return None
    if tail.endswith("-") and head[:1].islower() and tail[-2:-1].isalpha():
        return tail[:-1] + head
    if head[:1].islower() or (head[:1].isdigit() and not tail[-1:].isdigit()):
        return tail + " " + head
    return None


def _join_tables(prev: str, nxt: str) -> str | None:
    """One table if ``nxt`` continues ``prev`` (same number of columns)."""
    if not (_is_table(prev) and _is_table(nxt)):
        return None
    p_lines, n_lines = prev.strip().splitlines(), nxt.strip().splitlines()
    if _cols(p_lines[0]) != _cols(n_lines[0]):
        return None
    if len(n_lines) >= 2 and _TABLE_SEP.match(n_lines[1].strip()):
        # The continuation has its own header: drop it when it repeats the first one,
        # else keep its first row as data.
        same_header = re.sub(r"\s+", "", n_lines[0]) == re.sub(r"\s+", "", p_lines[0])
        n_lines = n_lines[2:] if same_header else [n_lines[0]] + n_lines[2:]
    return "\n".join(p_lines + n_lines)


_FLOAT = re.compile(r"^(\[DIAGRAM|!\[|```mermaid|\*\*(Figure|Fig\.|Table|Tabela|Figura)\b|(Figure|Fig\.|Figura)\s+\d)", re.I)


def _is_float(block: str) -> bool:
    """Figures and captions, which layout engines float to the top of a page."""
    return bool(_FLOAT.match(block.lstrip()))


_FOOTNOTE = re.compile(r"^\s*(\$?\^\{?\w+\}?\$?|<sup>|\[\^?\d+\]|[¹²³⁴⁵⁶⁷⁸⁹⁰*†‡§]|\d{1,3}[\s.)])")


def _last_body_block(blocks: list[str], start: int) -> int | None:
    """Index of the previous page's last body block, looking past its footnotes.

    A page often ends with ``---`` and its footnotes; the paragraph cut by the
    page break is the block just before that rule.
    """
    if len(blocks) <= start:
        return None
    last = len(blocks) - 1
    if blocks[last].startswith("<!--"):
        return None
    for rule in range(last, max(start, last - 5) - 1, -1):
        if blocks[rule].strip() in ("---", "***", "___"):
            notes = blocks[rule + 1:]
            if notes and all(_FOOTNOTE.match(n) and len(n) < 800 for n in notes) and rule - 1 >= start:
                return rule - 1
            break
    return last


def _stitch(pages: list[tuple[int, list[str]]], page_markers: bool) -> str:
    """Concatenate pages, joining blocks split by a page break."""
    blocks: list[str] = []
    page_start = 0
    for page_num, page_blocks in pages:
        marker = f"<!-- page {page_num} -->"
        prev_i = _last_body_block(blocks, page_start)
        if page_blocks and prev_i is not None:
            at_end = prev_i == len(blocks) - 1
            joined = _join_tables(blocks[prev_i], page_blocks[0]) if at_end else None
            if joined is not None:
                blocks[prev_i] = joined
                page_blocks = page_blocks[1:]
            else:
                # A sentence cut by the page break may continue after a floated figure.
                floats = 0
                while floats < min(6, len(page_blocks) - 1) and _is_float(page_blocks[floats]):
                    floats += 1
                joined = _join_paragraphs(blocks[prev_i], page_blocks[floats])
                if joined is not None:
                    blocks[prev_i] = joined
                    page_blocks = page_blocks[:floats] + page_blocks[floats + 1:]
        page_start = len(blocks) + (1 if page_markers else 0)
        if page_markers:
            blocks.append(marker)
        blocks.extend(page_blocks)
    return "\n\n".join(blocks)


def _signature(block: str) -> str:
    text = re.sub(r"[*_#`]", "", block).lower()
    text = re.sub(r"\d+", "#", text)
    return re.sub(r"\s+", " ", text).strip()


def _drop_running_heads(pages: list[list[str]], margins: list[list[str]] | None = None) -> list[list[str]]:
    """Remove running headers/footers the model kept despite the instructions.

    A short one-line block that opens or closes several pages with the same text
    (digits folded, so page numbers do not matter) is a running head, not content.
    """
    margins = margins or [[] for _ in pages]
    if len(pages) < 6:
        pages = [_drop_margin_lines(b, m) for b, m in zip(pages, margins, strict=True)]
        return pages

    def edges(blocks: list[str]) -> set[str]:
        sigs = set()
        for b in blocks[:1] + blocks[-1:]:
            if len(b) > 80 or "\n" in b.strip() or b.startswith(("<!--", "|")):
                continue
            sig = _signature(b)
            if re.search(r"[^\W\d_]", sig) or re.fullmatch(r"[#\s.\-–/|]*#[#\s.\-–/|]*", sig):
                sigs.add(sig)
        return sigs

    page_edges = [edges(b) for b in pages]
    out = []
    for i, blocks in enumerate(pages):
        # Count within neighbouring pages: a chapter's running head only repeats
        # inside that chapter.
        window = page_edges[max(0, i - _WINDOW): i + _WINDOW + 1]
        threshold = max(3, 0.3 * len(window))
        running = {s for s in page_edges[i] if sum(s in w for w in window) >= threshold}
        running |= {_signature(m) for m in margins[i]}
        blocks = list(blocks)
        if blocks and _signature(blocks[0]) in running:
            blocks = blocks[1:]
        if blocks and _signature(blocks[-1]) in running:
            blocks = blocks[:-1]
        out.append(blocks)
    return out


_WINDOW = 10


def _drop_margin_lines(blocks: list[str], margin: list[str]) -> list[str]:
    """Drop a first/last block that repeats a line printed in the page margin."""
    sigs = {_signature(m) for m in margin}
    if not sigs:
        return blocks
    blocks = list(blocks)
    if blocks and len(blocks[0]) <= 80 and _signature(blocks[0]) in sigs:
        blocks = blocks[1:]
    if blocks and len(blocks[-1]) <= 80 and _signature(blocks[-1]) in sigs:
        blocks = blocks[:-1]
    return blocks


def assemble(results: list[PageResult], toc: bool = False, page_markers: bool = True) -> str:
    """Concatenate page results into a single Markdown document."""
    ordered = sorted(results, key=lambda r: r.page_num)
    page_blocks = _drop_running_heads([_split_blocks(r.content) for r in ordered],
                                      [r.margin for r in ordered])
    combined = _stitch([(r.page_num, b) for r, b in zip(ordered, page_blocks, strict=True)], page_markers)
    combined = _collapse_blank_lines(combined)

    if toc:
        toc_block = _build_toc(combined)
        if toc_block:
            combined = toc_block + "\n\n---\n\n" + combined

    return combined + "\n"


def _collapse_blank_lines(text: str) -> str:
    """Collapse 3+ blank lines to 2, outside fenced code blocks."""
    parts = re.split(r"(```.*?```)", text, flags=re.S)
    return "".join(p if p.startswith("```") else re.sub(r"\n{3,}", "\n\n", p) for p in parts)


def _build_toc(content: str) -> str:
    entries: list[str] = []
    seen: dict[str, int] = {}
    in_code = False

    for line in content.splitlines():
        if line.startswith("```"):
            in_code = not in_code
        if in_code:
            continue
        m = re.match(r"^(#{1,3})\s+(.+)", line)
        if not m:
            continue
        level = len(m.group(1))
        title = m.group(2).strip()
        anchor = _to_anchor(title)
        n = seen.get(anchor, 0)
        seen[anchor] = n + 1
        if n:
            anchor = f"{anchor}-{n}"
        entries.append(f"{'  ' * (level - 1)}- [{title}](#{anchor})")

    if not entries:
        return ""

    return "## Table of Contents\n\n" + "\n".join(entries)


def _to_anchor(title: str) -> str:
    anchor = title.lower()
    anchor = re.sub(r"[^\w\s-]", "", anchor)
    anchor = re.sub(r"\s", "-", anchor)
    return anchor
