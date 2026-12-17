"""Page loading: everything that happens locally before a page is sent to the model.

Any file PyMuPDF opens is a document here: PDF, XPS, EPUB, MOBI, FB2, CBZ, SVG,
and image files (multi-page TIFF included). For each page this module

- renders the image at the resolution the model actually uses (a pixel budget,
  not a fixed DPI: vision models downscale anything bigger, so extra pixels only
  cost upload time),
- extracts the embedded text layer and decides whether it can be trusted,
- detects blank pages, so they never reach the API.

Documents are cached per process: worker processes render many pages of the same
file, and reopening a large PDF for every page is slow.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf as fitz

fitz.TOOLS.mupdf_display_errors(False)  # malformed structure trees spam stderr

# Kinds of page, as far as the text layer is concerned.
DIGITAL = "digital"      # real text layer: exact characters
OCR_LAYER = "ocr-layer"  # invisible text over a scan: someone else's OCR
SCANNED = "scanned"      # image only, no usable text
BLANK = "blank"          # nothing on it

RAW_IMAGE_MIMES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif",
}
IMAGE_EXTS = frozenset({*RAW_IMAGE_MIMES, ".bmp", ".tif", ".tiff", ".pnm", ".pgm", ".ppm", ".jxr", ".jpx", ".jp2"})
DOCUMENT_EXTS = frozenset({".pdf", ".xps", ".oxps", ".epub", ".mobi", ".fb2", ".cbz", ".svg"})
SUPPORTED_EXTS = IMAGE_EXTS | DOCUMENT_EXTS

# Use the glyphs that are drawn, not /ActualText: accessibility tags replace each
# formula with spoken words ("upper U equals StartFraction ...").
_IGNORE_ACTUALTEXT = getattr(fitz, "TEXT_IGNORE_ACTUALTEXT", 0)

_MAX_RAW_IMAGE_BYTES = 8 * 1024 * 1024
_MAX_GROUNDING_CHARS = 12_000


@dataclass(frozen=True)
class RenderOptions:
    max_pixels:   int = 3_100_000   # muse-spark's own cap is ~3.1 MP (~4,000 image tokens)
    max_dpi:      int = 300
    min_dpi:      int = 100
    fmt:          str = "jpeg"      # "jpeg" or "png"
    jpeg_quality: int = 90
    grounding:    str = "auto"      # "auto", "on" or "off"
    dpi:          int | None = None  # fixed DPI overrides the pixel budget
    running:      frozenset[str] = frozenset()  # running header/footer line signatures


@dataclass
class PageInput:
    image:       bytes
    mime:        str
    kind:        str
    text:        str = ""          # text layer to send as grounding ("" = none)
    width:       int = 0
    height:      int = 0
    dpi:         float = 0.0
    text_chars:  int = 0
    links:       list[tuple[str, str]] = field(default_factory=list)  # (anchor text, uri)
    margin:      list[str] = field(default_factory=list)  # short lines in the top/bottom margin


_DOCS: dict[str, fitz.Document] = {}


def open_document(path: str | Path) -> fitz.Document:
    key = str(path)
    doc = _DOCS.get(key)
    if doc is None or doc.is_closed:
        doc = fitz.open(key)
        _DOCS.clear()  # one document per worker at a time
        _DOCS[key] = doc
    return doc


def page_count(path: str | Path) -> int:
    with fitz.open(str(path)) as doc:
        return doc.page_count


def is_image_file(path: str | Path) -> bool:
    return Path(path).suffix.lower() in IMAGE_EXTS


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _choose_dpi(page: fitz.Page, opts: RenderOptions) -> float:
    if opts.dpi:
        return float(opts.dpi)
    w_in, h_in = page.rect.width / 72, page.rect.height / 72
    if w_in <= 0 or h_in <= 0:
        return 150.0
    dpi = math.sqrt(opts.max_pixels / (w_in * h_in))
    return max(opts.min_dpi, min(opts.max_dpi, dpi))


def _encode(pix: fitz.Pixmap, opts: RenderOptions) -> tuple[bytes, str]:
    if opts.fmt.lower() == "png":
        return pix.tobytes("png"), "image/png"
    return pix.tobytes("jpeg", jpg_quality=opts.jpeg_quality), "image/jpeg"


def render_page(page: fitz.Page, opts: RenderOptions) -> tuple[bytes, str, fitz.Pixmap, float]:
    """Render as displayed (rotation applied), within the pixel budget."""
    dpi = _choose_dpi(page, opts)
    pix = page.get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72), colorspace=fitz.csRGB, alpha=False)
    data, mime = _encode(pix, opts)
    return data, mime, pix, dpi


def _is_blank(pix: fitz.Pixmap) -> bool:
    """True when the rendered page is practically one flat colour."""
    small = fitz.Pixmap(fitz.csGRAY, pix) if pix.n != 1 else pix
    if small.width * small.height > 400_000:
        small.shrink(2 if small.width * small.height < 1_600_000 else 3)
    samples = small.samples
    if not samples:
        return True
    hist = [0] * 256
    for b in samples[:: max(1, len(samples) // 200_000)]:
        hist[b] += 1
    total = sum(hist)
    background = max(range(256), key=hist.__getitem__)
    # Pixels that clearly differ from the background colour.
    ink = sum(c for v, c in enumerate(hist) if abs(v - background) > 60)
    return ink / total < 0.0005


# ---------------------------------------------------------------------------
# Text layer
# ---------------------------------------------------------------------------

_BAD_CHAR = re.compile(r"[�-\x00-\x08\x0b\x0c\x0e-\x1f]")


def line_signature(line: str) -> str:
    """A line with digits and spacing folded, so "Page 12" and "Page 13" match."""
    line = unicodedata.normalize("NFKC", line).lower()
    line = re.sub(r"\d+", "#", line)
    return re.sub(r"\s+", " ", line).strip()


def _text_blocks(page: fitz.Page) -> list[tuple[float, float, str]]:
    flags = fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_MEDIABOX_CLIP | fitz.TEXT_DEHYPHENATE | _IGNORE_ACTUALTEXT
    return [(b[1], b[3], b[4]) for b in page.get_text("blocks", flags=flags) if b[6] == 0 and b[4].strip()]


def _is_running(block_text: str, running: frozenset[str]) -> bool:
    lines = [line_signature(ln) for ln in block_text.splitlines() if ln.strip()]
    return bool(lines) and all(ln in running for ln in lines)


def page_text(page: fitz.Page, running: frozenset[str] = frozenset()) -> str:
    """Text layer in content-stream order, without running headers and footers."""
    h = page.rect.height or 1
    parts: list[str] = []
    seen: set[str] = set()
    for y0, y1, t in _text_blocks(page):
        if (y1 <= 0.12 * h or y0 >= 0.88 * h) and _is_running(t, running):
            continue
        key = re.sub(r"\s+", " ", t).strip()
        if key in seen:  # some PDFs draw the same text twice (shadow or overlay)
            continue
        seen.add(key)
        parts.append(t.strip())
    text = unicodedata.normalize("NFKC", "\n\n".join(parts))
    return re.sub(r"[ \t]+", " ", text)


def running_lines(doc: fitz.Document, sample: int = 60) -> frozenset[str]:
    """Lines repeated near the top or bottom of many pages: running headers and footers.

    A line counts when, digits folded, it appears in the top or bottom 12% of at
    least 30% of the sampled pages (and on 3 pages or more).
    """
    n = doc.page_count
    if n < 3:
        return frozenset()
    step = max(1, n // sample)
    indices = range(0, n, step)
    counts: dict[str, int] = {}
    pages = 0
    for i in indices:
        page = doc[i]
        h = page.rect.height or 1
        sigs: set[str] = set()
        for y0, y1, text in _text_blocks(page):
            if y1 <= 0.12 * h or y0 >= 0.88 * h:
                sigs.update(line_signature(ln) for ln in text.splitlines() if ln.strip())
        for sig in sigs:
            counts[sig] = counts.get(sig, 0) + 1
        pages += 1
    threshold = max(3, 0.3 * pages)
    return frozenset(sig for sig, c in counts.items() if c >= threshold and len(sig) <= 160)


def _invisible_share(page: fitz.Page) -> float:
    """Share of characters drawn invisibly (render mode 3): the OCR layer of a scan."""
    try:
        traces = page.get_texttrace()
    except Exception:
        return 0.0
    total = invisible = 0
    for span in traces:
        n = len(span.get("chars", ()))
        total += n
        if span.get("type") == 3 or span.get("opacity", 1) == 0:
            invisible += n
    return invisible / total if total else 0.0


def text_is_garbled(text: str) -> bool:
    """Broken font encodings yield replacement or private-use glyphs, or no letters."""
    if not text:
        return True
    bad = len(_BAD_CHAR.findall(text))
    # Dot leaders (tables of contents) and spacing say nothing about the encoding.
    core = re.sub(r"(?:[.·…_-]\s*){3,}|\s+", "", text)
    if not core:
        return True
    letters = sum(ch.isalpha() for ch in core)
    return bad / len(text) > 0.02 or letters / len(core) < 0.3


_MAX_LINKS = 15


def _margin_lines(page: fitz.Page) -> list[str]:
    """Short text lines in the top or bottom 8% of the page: likely running heads."""
    h = page.rect.height or 1
    out: list[str] = []
    for y0, y1, text in _text_blocks(page):
        if not (y1 <= 0.08 * h or y0 >= 0.92 * h):
            continue
        for line in text.splitlines():
            line = re.sub(r"\s+", " ", line).strip()
            if line and len(line) <= 80 and line not in out:
                out.append(line)
    return out[:8]


def _links(page: fitz.Page) -> list[tuple[str, str]]:
    """External links worth writing into the Markdown.

    A URL reached from several different anchors is a publisher's reference hub
    (one link per author name), not content, so it is left out.
    """
    anchors: dict[str, list[str]] = {}
    for link in page.get_links():
        uri = link.get("uri")
        if not uri or not uri.startswith(("http://", "https://", "mailto:")):
            continue
        anchor = page.get_textbox(link["from"]).strip()
        anchor = re.sub(r"\s+", " ", anchor).replace("�", "").strip(" ,;")
        if anchor and len(anchor) <= 100 and anchor not in anchors.setdefault(uri, []):
            anchors[uri].append(anchor)
    out = [(names[0], uri) for uri, names in anchors.items() if len(names) == 1]
    return out[:_MAX_LINKS]


# ---------------------------------------------------------------------------
# Public entry point (runs in a worker process)
# ---------------------------------------------------------------------------

def load_page(path: str, index: int, opts: RenderOptions) -> PageInput:
    """Render page ``index`` (0-based) of ``path`` and gather its local facts."""
    suffix = Path(path).suffix.lower()
    if suffix in IMAGE_EXTS:
        return _load_image(path, index, opts)

    doc = open_document(path)
    page = doc[index]
    data, mime, pix, dpi = render_page(page, opts)

    text = page_text(page, opts.running)
    invisible = _invisible_share(page) if text else 0.0
    usable = len(text) >= 20 and not text_is_garbled(text)

    if not text and not page.get_images() and _is_blank(pix):
        kind = BLANK
    elif not usable:
        kind = BLANK if _is_blank(pix) else SCANNED
    elif invisible > 0.5:
        kind = OCR_LAYER
    else:
        kind = DIGITAL

    text = text.replace("�", "")  # unmapped glyphs: the image has the real character
    send_text = ""
    if opts.grounding == "on" and usable:
        send_text = text
    elif opts.grounding == "auto" and kind == DIGITAL:
        send_text = text
    if len(send_text) > _MAX_GROUNDING_CHARS:
        send_text = send_text[:_MAX_GROUNDING_CHARS] + "\n[… text layer truncated]"

    return PageInput(
        image=data, mime=mime, kind=kind, text=send_text,
        width=pix.width, height=pix.height, dpi=round(dpi, 1), text_chars=len(text),
        links=_links(page) if kind == DIGITAL else [],
        margin=_margin_lines(page) if kind in (DIGITAL, OCR_LAYER) else [],
    )


def page_facts(path: str, index: int, opts: RenderOptions) -> dict:
    """What an estimate needs, without rendering: kind, pixels, text-layer size."""
    if Path(path).suffix.lower() in IMAGE_EXTS:
        page = open_document(path)[index]
        px = page.rect.width * page.rect.height * (96 / 72) ** 2
        return {"kind": SCANNED, "pixels": int(min(px, opts.max_pixels)), "text_chars": 0, "grounding_chars": 0}
    page = open_document(path)[index]
    dpi = _choose_dpi(page, opts)
    pixels = int(page.rect.width * page.rect.height * (dpi / 72) ** 2)
    text = page_text(page, opts.running)
    usable = len(text) >= 20 and not text_is_garbled(text)
    if not text and not page.get_images():
        kind = BLANK if not page.get_drawings() else SCANNED
    elif not usable:
        kind = SCANNED
    elif _invisible_share(page) > 0.5:
        kind = OCR_LAYER
    else:
        kind = DIGITAL
    grounded = (opts.grounding == "on" and usable) or (opts.grounding == "auto" and kind == DIGITAL)
    chars = len(text) if kind == DIGITAL else 0
    return {"kind": kind, "pixels": pixels, "text_chars": chars,
            "grounding_chars": min(len(text), _MAX_GROUNDING_CHARS) if grounded else 0}


def _load_image(path: str, index: int, opts: RenderOptions) -> PageInput:
    """Image files: send them as they are when the API accepts them, else re-encode."""
    p = Path(path)
    raw_mime = RAW_IMAGE_MIMES.get(p.suffix.lower())
    if raw_mime and index == 0:
        data = p.read_bytes()
        try:
            pix = fitz.Pixmap(data)
            w, h = pix.width, pix.height
        except Exception:
            w = h = 0
        if w and w * h <= opts.max_pixels * 1.3 and len(data) <= _MAX_RAW_IMAGE_BYTES:
            return PageInput(image=data, mime=raw_mime, kind=SCANNED, width=w, height=h)

    doc = open_document(path)  # TIFF/BMP/oversized photos; multi-page TIFF works too
    page = doc[index]
    # Image "pages" are sized at 96 dpi; scale to the pixel budget, never upscale past 2x.
    px_w, px_h = page.rect.width * 96 / 72, page.rect.height * 96 / 72
    scale = min(2.0, math.sqrt(opts.max_pixels / max(1.0, px_w * px_h)))
    dpi = 96 * scale
    pix = page.get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72), colorspace=fitz.csRGB, alpha=False)
    data, mime = _encode(pix, opts)
    return PageInput(image=data, mime=mime, kind=SCANNED, width=pix.width, height=pix.height, dpi=round(dpi, 1))


# ---------------------------------------------------------------------------
# Document-level facts (main process, once per run)
# ---------------------------------------------------------------------------

@dataclass
class DocumentInfo:
    title:    str = ""
    author:   str = ""
    outline:  dict[int, list[tuple[int, str]]] = field(default_factory=dict)  # page → [(level, title)]
    running:  frozenset[str] = frozenset()


def document_info(path: str | Path) -> DocumentInfo:
    if is_image_file(path):
        return DocumentInfo()
    with fitz.open(str(path)) as doc:
        meta = doc.metadata or {}
        info = DocumentInfo(title=(meta.get("title") or "").strip(), author=(meta.get("author") or "").strip())
        try:
            toc = doc.get_toc(simple=True)
        except Exception:
            toc = []
        try:
            info.running = running_lines(doc)
        except Exception:
            pass
        for level, title, page in toc:
            title = re.sub(r"\s+", " ", str(title)).strip()
            if page >= 1 and title:
                info.outline.setdefault(page, []).append((level, title))
    return info
