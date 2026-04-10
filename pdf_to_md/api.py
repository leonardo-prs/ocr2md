"""pdf_to_md — Convert technical PDFs to Markdown via OpenRouter vision LLM.

Quickstart
----------
Put your credentials in a .env file at the project root (or export them):

    OPENROUTER_API_KEY=sk-or-...
    OPENROUTER_MODEL=google/gemini-2.5-pro-exp-03-25   # optional default

Then convert:

    import asyncio
    from pdf_to_md import convert_pdf

    md = asyncio.run(convert_pdf("manual.pdf"))

Or synchronously:

    from pdf_to_md import convert_pdf_sync

    md = convert_pdf_sync("manual.pdf", pages="1-20")

You can always pass api_key / model explicitly to override the env vars:

    md = convert_pdf_sync("manual.pdf", api_key="sk-or-...", model="...")
"""

import asyncio
import logging
import os
import re
from pathlib import Path

import fitz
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

from .assembler import _build_toc, assemble
from .converter import FatalAPIError, convert_page
from .extractor import extract_page_markdown
from .models import ConversionConfig, PageResult
from .rasterizer import get_page_count, get_page_image

# Load .env once at import time so env vars are available immediately
load_dotenv()

logger = logging.getLogger(__name__)
_console = Console(stderr=True)


# ---------------------------------------------------------------------------
# Page-range parsing
# ---------------------------------------------------------------------------


def parse_pages(pages_str: str, total: int) -> list[int]:
    """Parse a page spec like '1-50', '1,5,10', or 'all' → sorted 1-based list."""
    if pages_str.lower() == "all":
        return list(range(1, total + 1))

    result: set[int] = set()
    for part in pages_str.split(","):
        part = part.strip()
        if "-" in part:
            start_s, end_s = part.split("-", 1)
            result.update(range(int(start_s), int(end_s) + 1))
        else:
            result.add(int(part))

    return sorted(p for p in result if 1 <= p <= total)


# ---------------------------------------------------------------------------
# Partial-file helpers (resume + crash safety)
# ---------------------------------------------------------------------------


def _already_converted(partial_path: Path) -> set[int]:
    if not partial_path.exists():
        return set()
    text = partial_path.read_text(encoding="utf-8")
    return {int(m) for m in re.findall(r"<!-- page (\d+) -->", text)}


def _append_page(partial_path: Path, result: PageResult) -> None:
    with partial_path.open("a", encoding="utf-8") as f:
        if partial_path.stat().st_size > 0:
            f.write("\n\n---\n\n")
        f.write(f"<!-- page {result.page_num} -->\n\n")
        f.write(result.content)


def _parse_partial_file(partial_path: Path) -> list[PageResult]:
    """Parse a .partial file back into PageResult objects (unordered)."""
    if not partial_path.exists():
        return []
    text = partial_path.read_text(encoding="utf-8")
    results: list[PageResult] = []
    for chunk in text.split("\n\n---\n\n"):
        m = re.match(r"<!-- page (\d+) -->\n\n(.*)", chunk, re.DOTALL)
        if m:
            page_num = int(m.group(1))
            content = m.group(2).rstrip()
            failed = content.startswith("<!-- CONVERSION_FAILED")
            results.append(PageResult(page_num=page_num, content=content, failed=failed))
    return results


# ---------------------------------------------------------------------------
# Core async conversion runner
# ---------------------------------------------------------------------------


async def _run_conversion(
    config: ConversionConfig,
    partial_path: Path,
    show_progress: bool = True,
) -> None:
    """Convert all pages not yet present in the partial file."""
    already_done = _already_converted(partial_path)

    doc = fitz.open(str(config.pdf_path))
    pages_to_convert = config.pages or list(range(1, doc.page_count + 1))
    remaining = [p for p in pages_to_convert if p not in already_done]

    if already_done and show_progress:
        _console.print(
            f"[yellow]Resuming: {len(already_done)} pages already done, "
            f"{len(remaining)} remaining.[/yellow]"
        )

    if not remaining:
        doc.close()
        return

    sem = asyncio.Semaphore(config.concurrency)
    failed_count = 0

    async def process_page(page_num: int) -> PageResult:
        nonlocal failed_count
        async with sem:
            image_bytes = get_page_image(doc, page_num - 1, config.dpi)
            grounding = (
                extract_page_markdown(doc, page_num - 1) if config.grounding else ""
            )
            result = await convert_page(image_bytes, grounding, config, page_num)
            _append_page(partial_path, result)
            if result.failed:
                failed_count += 1
            return result

    if show_progress:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            TimeRemainingColumn(),
            TextColumn("[red]{task.fields[failed]} failed[/red]"),
            console=_console,
        ) as progress:
            task = progress.add_task(
                f"Converting {config.pdf_path.name}",
                total=len(remaining),
                failed=0,
            )

            async def tracked(page_num: int) -> PageResult:
                result = await process_page(page_num)
                progress.update(task, advance=1, failed=failed_count)
                return result

            await asyncio.gather(*[tracked(p) for p in remaining])
    else:
        await asyncio.gather(*[process_page(p) for p in remaining])

    doc.close()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


async def convert_pdf(
    pdf_path: str | Path,
    *,
    api_key: str | None = None,
    model: str | None = None,
    output_path: str | Path | None = None,
    pages: str = "all",
    dpi: int = 150,
    concurrency: int = 3,
    grounding: bool = True,
    toc: bool = False,
    show_progress: bool = True,
    resume_path: str | Path | None = None,
) -> str:
    """Convert a PDF file to Markdown using an OpenRouter vision LLM.

    Parameters
    ----------
    pdf_path:
        Path to the input PDF.
    api_key:
        OpenRouter API key.  Falls back to the ``OPENROUTER_API_KEY`` env var
        (or .env file).
    model:
        OpenRouter model ID, e.g. ``"google/gemini-2.5-pro-exp-03-25"``.
        Falls back to the ``OPENROUTER_MODEL`` env var.
    output_path:
        Where to write the final .md file.  If omitted the result is only
        returned as a string (no file is written).
    pages:
        Page selection: ``"all"``, ``"1-50"``, ``"1,5,10"``, etc.
    dpi:
        Rasterisation DPI.  Higher = better quality, larger request payload.
    concurrency:
        Max parallel LLM requests.
    grounding:
        Pass the PDF text layer to the LLM as grounding context (recommended).
    toc:
        Prepend a Table of Contents generated from headings.
    show_progress:
        Print a rich progress bar to stderr.
    resume_path:
        Path to an existing ``.md.partial`` file to resume from.

    Returns
    -------
    str
        The complete Markdown document.

    Raises
    ------
    FatalAPIError
        On HTTP 401 (invalid key) or 402 (insufficient credits).
    FileNotFoundError
        If *pdf_path* does not exist.
    ValueError
        If no API key or model can be resolved.
    """
    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    # Resolve credentials from args → env
    resolved_key = api_key or os.environ.get("OPENROUTER_API_KEY")
    if not resolved_key:
        raise ValueError(
            "No API key provided. Pass api_key=... or set OPENROUTER_API_KEY "
            "in your environment or .env file."
        )

    resolved_model = model or os.environ.get("OPENROUTER_MODEL")
    if not resolved_model:
        raise ValueError(
            "No model specified. Pass model=... or set OPENROUTER_MODEL "
            "in your environment or .env file."
        )

    # Resolve output / partial paths
    if output_path is not None:
        output_path = Path(output_path)
        partial_path = output_path.with_suffix(".md.partial")
    else:
        partial_path = pdf_path.with_suffix(".md.partial")

    if resume_path is not None:
        partial_path = Path(resume_path)

    total_pages = get_page_count(str(pdf_path))
    page_list = parse_pages(pages, total_pages)

    config = ConversionConfig(
        pdf_path=pdf_path,
        output_path=output_path or pdf_path.with_suffix(".md"),
        model=resolved_model,
        dpi=dpi,
        pages=page_list,
        concurrency=concurrency,
        api_key=resolved_key,
        grounding=grounding,
    )

    if show_progress:
        _console.print(
            f"[bold]pdf-to-md[/bold] · {pdf_path.name} · "
            f"{len(page_list)} pages · model: {resolved_model} · dpi: {dpi}"
        )

    await _run_conversion(config, partial_path, show_progress)

    # Reconstruct from partial file in correct page order
    all_results = _parse_partial_file(partial_path)
    final_text = assemble(all_results, toc=toc)

    if output_path is not None:
        output_path.write_text(final_text, encoding="utf-8")
        if show_progress:
            _console.print(f"[green]Done.[/green] Output: {output_path}")

    partial_path.unlink(missing_ok=True)
    return final_text


def convert_pdf_sync(
    pdf_path: str | Path,
    *,
    api_key: str | None = None,
    model: str | None = None,
    **kwargs,
) -> str:
    """Synchronous wrapper around :func:`convert_pdf`.

    Suitable for scripts and notebooks.  In async contexts use
    ``await convert_pdf(...)`` directly.
    """
    return asyncio.run(
        convert_pdf(pdf_path, api_key=api_key, model=model, **kwargs)
    )
