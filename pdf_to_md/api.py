"""pdf_to_md public API.

Two entry points:

    convert_sync(input, ...)   # synchronous — use in scripts
    convert(input, ...)        # async — use inside async code

``input`` can be:
  - a PDF file path (str or Path)           → each page is rasterised + sent to the LLM
  - a single image file path                → sent directly to the LLM
  - a list of image file paths              → processed concurrently, assembled in order

All results are returned as a Markdown string and, optionally, written to disk.
"""

import asyncio
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dotenv import load_dotenv
from rich.console import Console
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)

from .assembler import assemble
from .converter import FatalAPIError, convert_page
from .extractor import extract_page_markdown
from .models import ConversionConfig, PageResult
from .rasterizer import get_page_count, get_page_image
from .throttle import AdaptiveThrottler

def _load_env(env_file: str | Path | None = None) -> None:
    """Load .env file with priority: explicit path > CWD .env > nothing."""
    import sys
    if env_file is not None:
        path = Path(env_file).expanduser()
        if not path.exists():
            raise FileNotFoundError(f"Env file not found: {path}")
        load_dotenv(dotenv_path=path)
        return

    cwd_env = Path.cwd() / ".env"
    if cwd_env.exists():
        load_dotenv(dotenv_path=cwd_env)

logger = logging.getLogger(__name__)
_console = Console(stderr=True)

_MIME_MAP: dict[str, str] = {
    ".png":  "image/png",
    ".jpg":  "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif":  "image/gif",
    ".bmp":  "image/bmp",
    ".tiff": "image/tiff",
    ".tif":  "image/tiff",
}
_IMAGE_EXTS = frozenset(_MIME_MAP)


# ---------------------------------------------------------------------------
# Credentials helper
# ---------------------------------------------------------------------------

def _resolve_credentials(
    api_key: str | None,
    model: str | None,
    base_url: str | None = None,
    provider: str | None = None,
) -> tuple[str, str, str | None, str | None]:
    """Resolve API key, model, base URL and provider name.

    Priority:
    1. Parameters passed directly.
    2. Provider-prefixed env vars (e.g. OPENCODE_GO_API_KEY).
    3. Generic env vars (API_BASE_URL, API_KEY, MODEL).
    4. Legacy OpenRouter env vars (OPENROUTER_API_KEY, OPENROUTER_MODEL).
    """
    resolved_provider = provider

    if resolved_provider is not None:
        # Provider-prefixed mode (e.g. --provider opencode-go)
        prefix = resolved_provider.upper().replace("-", "_")
        resolved_base = base_url or os.environ.get(f"{prefix}_BASE_URL")
        key = api_key or os.environ.get(f"{prefix}_API_KEY")
        mdl = model or os.environ.get(f"{prefix}_MODEL")

        # If provider-specific vars are missing, fall through to generic/legacy
        if key and mdl:
            return key, mdl, resolved_base, resolved_provider

    # Generic provider mode (base_url or API_BASE_URL set)
    resolved_base = base_url or os.environ.get("API_BASE_URL")
    if resolved_base is not None:
        key = api_key or os.environ.get("API_KEY") or os.environ.get("OPENROUTER_API_KEY")
        if not key:
            raise ValueError(
                "No API key provided. Pass api_key=... or set API_KEY / OPENROUTER_API_KEY."
            )
        mdl = model or os.environ.get("MODEL") or os.environ.get("OPENROUTER_MODEL")
        if not mdl:
            raise ValueError(
                "No model specified. Pass model=... or set MODEL / OPENROUTER_MODEL."
            )
        return key, mdl, resolved_base, resolved_provider

    # Legacy OpenRouter mode (default)
    key = api_key or os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise ValueError(
            "No API key provided. Pass api_key=... or set OPENROUTER_API_KEY."
        )
    mdl = model or os.environ.get("OPENROUTER_MODEL")
    if not mdl:
        raise ValueError(
            "No model specified. Pass model=... or set OPENROUTER_MODEL."
        )
    return key, mdl, None, resolved_provider


# ---------------------------------------------------------------------------
# Page-range parsing
# ---------------------------------------------------------------------------

def parse_pages(pages_str: str, total: int) -> list[int]:
    """Parse a page spec like ``'1-50'``, ``'1,5,10'``, or ``'all'``."""
    if pages_str.lower() == "all":
        return list(range(1, total + 1))
    result: set[int] = set()
    for part in pages_str.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            result.update(range(int(a), int(b) + 1))
        else:
            result.add(int(part))
    return sorted(p for p in result if 1 <= p <= total)


# ---------------------------------------------------------------------------
# Partial-file helpers (resume + crash safety)
# ---------------------------------------------------------------------------

def _already_converted(partial_path: Path) -> set[int]:
    if not partial_path.exists():
        return set()
    return {int(m) for m in re.findall(r"<!-- page (\d+) -->",
                                        partial_path.read_text(encoding="utf-8"))}


def _append_page(partial_path: Path, result: PageResult) -> None:
    with partial_path.open("a", encoding="utf-8") as f:
        if partial_path.stat().st_size > 0:
            f.write("\n\n---\n\n")
        f.write(f"<!-- page {result.page_num} -->\n\n{result.content}")


def _parse_partial(partial_path: Path) -> list[PageResult]:
    if not partial_path.exists():
        return []
    results: list[PageResult] = []
    for chunk in partial_path.read_text(encoding="utf-8").split("\n\n---\n\n"):
        m = re.match(r"<!-- page (\d+) -->\n\n(.*)", chunk, re.DOTALL)
        if m:
            num, content = int(m.group(1)), m.group(2).rstrip()
            results.append(PageResult(
                page_num=num,
                content=content,
                failed=content.startswith("<!-- CONVERSION_FAILED"),
            ))
    return results


# ---------------------------------------------------------------------------
# Progress bar factory
# ---------------------------------------------------------------------------

def _make_progress() -> Progress:
    return Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
        TextColumn("[cyan]conc={task.fields[conc]}[/cyan]"),
        TextColumn("[red]{task.fields[failed]} failed[/red]"),
        console=_console,
    )


# ---------------------------------------------------------------------------
# PDF runner
# ---------------------------------------------------------------------------

async def _run_pdf(
    config: ConversionConfig,
    partial_path: Path,
    show_progress: bool,
) -> None:
    """Convert all un-converted pages of a PDF using the adaptive throttler.

    Rasterisation (CPU) runs in a dedicated thread pool and outside the
    concurrency slot so it never occupies an API permit while doing local work.
    The throttler starts at ``len(remaining)`` and backs off on 429s.
    """
    already_done = _already_converted(partial_path)
    total_pages = get_page_count(str(config.pdf_path))
    all_pages = config.pages or list(range(1, total_pages + 1))
    remaining = [p for p in all_pages if p not in already_done]

    if already_done and show_progress:
        _console.print(
            f"[yellow]Resuming: {len(already_done)} done, "
            f"{len(remaining)} remaining.[/yellow]"
        )

    if not remaining:
        return

    throttler = AdaptiveThrottler(initial=len(remaining))
    failed_count = 0
    loop = asyncio.get_running_loop()

    # Dedicated thread pool so CPU-bound rasterisation is capped independently
    # of the API throttler.
    cpu_workers = min(os.cpu_count() or 4, 8)
    with ThreadPoolExecutor(max_workers=cpu_workers, thread_name_prefix="raster") as cpu_pool:
        mime_type = (
            "image/jpeg" if config.image_format.lower() in ("jpeg", "jpg")
            else "image/png"
        )

        def _rasterise(page_num: int) -> tuple[bytes, str]:
            image_bytes = get_page_image(
                str(config.pdf_path),
                page_num - 1,
                dpi=config.dpi,
                fmt=config.image_format,
                quality=config.jpeg_quality,
            )
            grounding = ""
            if config.grounding:
                grounding = extract_page_markdown(str(config.pdf_path), page_num - 1)
            return image_bytes, grounding

        async def process(page_num: int) -> PageResult:
            nonlocal failed_count
            # Step 1 — rasterise outside the slot (CPU work, no API permit consumed)
            image_bytes, grounding = await loop.run_in_executor(cpu_pool, _rasterise, page_num)
            # Step 2 — acquire slot, call API
            async with throttler.slot():
                result = await convert_page(
                    image_bytes, grounding, config, page_num,
                    mime_type=mime_type, throttler=throttler,
                )
            # Step 3 — bookkeeping
            _append_page(partial_path, result)
            if result.failed:
                failed_count += 1
            else:
                await throttler.maybe_probe_up()
            return result

        if show_progress:
            with _make_progress() as progress:
                task = progress.add_task(
                    f"Converting {config.pdf_path.name}",
                    total=len(remaining), conc=len(remaining), failed=0,
                )
                async def tracked(p: int) -> PageResult:
                    r = await process(p)
                    progress.update(task, advance=1, conc=throttler.current, failed=failed_count)
                    return r
                await asyncio.gather(*[tracked(p) for p in remaining])
        else:
            await asyncio.gather(*[process(p) for p in remaining])


# ---------------------------------------------------------------------------
# Image runner
# ---------------------------------------------------------------------------

async def _run_images(
    paths: list[Path],
    config: ConversionConfig,
    show_progress: bool,
) -> list[PageResult]:
    """OCR a list of images concurrently with the adaptive throttler."""
    throttler = AdaptiveThrottler(initial=len(paths))
    failed_count = 0
    loop = asyncio.get_running_loop()

    async def process(idx: int, path: Path) -> PageResult:
        nonlocal failed_count
        mime        = _MIME_MAP.get(path.suffix.lower(), "image/png")
        image_bytes = await loop.run_in_executor(None, path.read_bytes)
        async with throttler.slot():
            result = await convert_page(
                image_bytes, "", config, page_num=idx,
                mime_type=mime, throttler=throttler,
            )
        if result.failed:
            failed_count += 1
        else:
            await throttler.maybe_probe_up()
        return result

    if show_progress:
        with _make_progress() as progress:
            task = progress.add_task(
                "OCR images", total=len(paths), conc=len(paths), failed=0,
            )
            async def tracked(idx: int, path: Path) -> PageResult:
                r = await process(idx, path)
                progress.update(task, advance=1, conc=throttler.current, failed=failed_count)
                return r
            results = await asyncio.gather(*[tracked(i + 1, p) for i, p in enumerate(paths)])
    else:
        results = await asyncio.gather(*[process(i + 1, p) for i, p in enumerate(paths)])

    return list(results)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def convert(
    input: str | Path | list[str | Path],
    *,
    api_key:       str | None        = None,
    model:         str | None        = None,
    output_path:   str | Path | None = None,
    pages:         str               = "all",
    dpi:           int               = 150,
    grounding:     bool              = False,
    image_format:  str               = "jpeg",
    jpeg_quality:  int               = 85,
    prompt_path:   str | Path | None = None,
    toc:           bool              = False,
    show_progress: bool              = True,
    resume_path:   str | Path | None = None,
    base_url:      str | None        = None,
    provider:      str | None        = None,
    env_file:      str | Path | None = None,
) -> str:
    """Convert a PDF or image(s) to Markdown using an OpenRouter vision LLM.

    Parameters
    ----------
    input:
        - Path to a **PDF** file → each page is rasterised and converted.
        - Path to a single **image** (PNG, JPG, WEBP, GIF, BMP, TIFF).
        - **List** of image paths → processed concurrently, assembled in order.
    api_key:
        API key. Falls back to ``OPENROUTER_API_KEY`` (legacy) or ``API_KEY``
        env var when ``base_url`` is set.
    model:
        Model ID. Falls back to ``OPENROUTER_MODEL`` (legacy) or ``MODEL``
        env var when ``base_url`` is set.
    output_path:
        Where to write the ``.md`` file.  Omit to return only the string.
    pages:
        PDF only — page selection: ``"all"``, ``"1-50"``, ``"1,5,10"``, etc.
    dpi:
        PDF only — rasterisation DPI (default 150).
    grounding:
        PDF only — send the text layer alongside the image to reduce
        hallucinations.  Default ``False`` (vision-only is faster and
        usually sufficient).  Requires ``pymupdf4llm`` to be installed.
    image_format:
        PDF only — ``"jpeg"`` or ``"png"``.  JPEG produces smaller
        payloads (faster uploads).  Default ``"jpeg"``.
    jpeg_quality:
        PDF only — JPEG quality 1-100 when ``image_format="jpeg"``.
        Default 85.
    prompt_path:
        Path to a custom prompt Markdown file.  If omitted, the default
        ``prompt.md`` in the project root is used.
    toc:
        Prepend a Table of Contents built from headings.  Default ``False``.
    show_progress:
        Print a rich progress bar to stderr.  Default ``True``.
    resume_path:
        PDF only — path to an existing ``.md.partial`` file to resume from.
    base_url:
        Custom LLM API base URL (e.g. ``https://opencode.ai/zen/go/v1/chat/completions``).
        When provided the provider is auto-detected and headers are adapted.
        Falls back to ``API_BASE_URL`` env var.  Omit to use OpenRouter.
    provider:
        Provider preset name: ``"openrouter"``, ``"opencode-go"``, ``"opencode-zen"``.
        When set, credentials are read from prefixed env vars
        (e.g. ``OPENCODE_GO_API_KEY``, ``OPENCODE_GO_MODEL``).
        This takes precedence over generic ``API_KEY`` / ``API_BASE_URL`` vars.
    env_file:
        Path to a ``.env`` file with credentials. Takes precedence over a
        ``.env`` in the current working directory.

    Returns
    -------
    str
        The complete Markdown document.
    """
    _load_env(env_file)

    key, mdl, resolved_base, resolved_provider = _resolve_credentials(
        api_key, model, base_url, provider
    )

    # ── Dispatch: list of images ──────────────────────────────────────────────
    if isinstance(input, list):
        paths = [Path(p) for p in input]
        for p in paths:
            if not p.exists():
                raise FileNotFoundError(f"Image not found: {p}")
        config = ConversionConfig(
            api_key=key, model=mdl, grounding=False, ocr_mode=True,
            prompt_path=Path(prompt_path) if prompt_path else None,
            base_url=resolved_base,
            provider=resolved_provider,
        )
        if show_progress:
            _console.print(f"[bold]pdf-to-md[/bold] · {len(paths)} images · model: {mdl}")
        results = await _run_images(paths, config, show_progress)
        md = assemble(results, toc=toc)
        if output_path:
            Path(output_path).write_text(md, encoding="utf-8")
            if show_progress:
                _console.print(f"[green]Done.[/green] Output: {output_path}")
        return md

    # ── Dispatch: single file (PDF or image) ─────────────────────────────────
    path = Path(input)
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")

    suffix = path.suffix.lower()

    # ── Single image ─────────────────────────────────────────────────────────
    if suffix in _IMAGE_EXTS:
        mime        = _MIME_MAP[suffix]
        image_bytes = path.read_bytes()
        config      = ConversionConfig(
            api_key=key, model=mdl, grounding=False, ocr_mode=True,
            prompt_path=Path(prompt_path) if prompt_path else None,
            base_url=resolved_base,
            provider=resolved_provider,
        )
        if show_progress:
            _console.print(f"[bold]pdf-to-md[/bold] · {path.name} · model: {mdl}")
        result = await convert_page(image_bytes, "", config, page_num=1, mime_type=mime)
        if result.failed:
            raise RuntimeError(f"OCR failed for {path}: LLM returned empty content.")
        md = result.content
        if output_path:
            Path(output_path).write_text(md, encoding="utf-8")
            if show_progress:
                _console.print(f"[green]Done.[/green] Output: {output_path}")
        return md

    # ── PDF ───────────────────────────────────────────────────────────────────
    if suffix != ".pdf":
        raise ValueError(
            f"Unsupported file type: '{suffix}'. "
            "Pass a .pdf, an image, or a list of images."
        )

    out = Path(output_path) if output_path else None
    if out:
        partial = out.with_suffix(".md.partial")
    else:
        partial = path.with_suffix(".md.partial")
    if resume_path:
        partial = Path(resume_path)

    total_pages = get_page_count(str(path))
    page_list   = parse_pages(pages, total_pages)

    config = ConversionConfig(
        pdf_path     = path,
        output_path  = out or path.with_suffix(".md"),
        model        = mdl,
        dpi          = dpi,
        pages        = page_list,
        api_key      = key,
        grounding    = grounding,
        image_format = image_format,
        jpeg_quality = jpeg_quality,
        prompt_path  = Path(prompt_path) if prompt_path else None,
        base_url     = resolved_base,
        provider     = resolved_provider,
    )

    if show_progress:
        fmt_label = f"{image_format}" if image_format.lower() != "jpeg" else f"jpeg q{jpeg_quality}"
        _console.print(
            f"[bold]pdf-to-md[/bold] · {path.name} · "
            f"{len(page_list)} pages · model: {mdl} · dpi: {dpi} · {fmt_label}"
        )

    await _run_pdf(config, partial, show_progress)

    all_results = _parse_partial(partial)
    md = assemble(all_results, toc=toc)

    if out:
        out.write_text(md, encoding="utf-8")
        if show_progress:
            _console.print(f"[green]Done.[/green] Output: {out}")

    partial.unlink(missing_ok=True)
    return md


def convert_sync(
    input: str | Path | list[str | Path],
    *,
    api_key:  str | None = None,
    model:    str | None = None,
    base_url: str | None = None,
    provider: str | None = None,
    env_file: str | Path | None = None,
    **kwargs,
) -> str:
    """Synchronous wrapper around :func:`convert`.

    Identical parameters. Use in scripts or notebooks; use ``await convert(...)``
    inside async code.
    """
    return asyncio.run(
        convert(input, api_key=api_key, model=model, base_url=base_url, provider=provider, env_file=env_file, **kwargs)
    )
