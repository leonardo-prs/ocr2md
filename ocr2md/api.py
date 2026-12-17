"""ocr2md public API.

Entry points:

    convert_document(input, ...)   # async → ConvertedDocument (markdown + per page)
    convert_many(inputs, ...)      # async → list[ConvertedDocument], one per input
    estimate(inputs, ...)          # no API calls: pages, kinds, tokens and cost
    *_sync variants                # blocking; for scripts

An input is a document path (PDF, XPS, EPUB, MOBI, FB2, CBZ, SVG, TIFF), an image
path, or (for ``convert_document``) a list of image paths merged into one document.

Credentials and the model come from the user's config (``ocr2md setup``); every
setting can be overridden by keyword argument. See ``settings`` for the rules.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
import uuid
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path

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

from . import catalog, quality, settings
from .assembler import assemble
from .converter import (
    FatalAPIError,
    Reply,
    RunState,
    Usage,
    build_user_text,
    failed_result,
    load_prompt,
    make_client,
    make_endpoint,
    request_markdown,
    usage_fields,
)
from .document import (
    BLANK,
    DIGITAL,
    IMAGE_EXTS,
    SUPPORTED_EXTS,
    DocumentInfo,
    PageInput,
    RenderOptions,
    document_info,
    load_page,
    page_count,
    page_facts,
)
from .models import ConversionConfig, ConvertedDocument, PageResult
from .models import Usage as UsageTotals
from .settings import ConfigError
from .throttle import AdaptiveThrottler

logger = logging.getLogger(__name__)
_console = Console(stderr=True)

Input = str | Path | Sequence[str | Path]


# ---------------------------------------------------------------------------
# Page ranges
# ---------------------------------------------------------------------------

def parse_pages(pages_str: str, total: int) -> list[int]:
    """Parse a page spec like ``'1-50'``, ``'1,5,10'``, ``'10-'`` or ``'all'``."""
    if pages_str.lower() == "all":
        return list(range(1, total + 1))
    result: set[int] = set()
    for part in pages_str.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                a, b = part.split("-", 1)
                result.update(range(int(a or 1), int(b or total) + 1))
            else:
                result.add(int(part))
        except ValueError:
            raise ValueError(f"Bad page range '{part}'. Use forms like 1-50, 1,5,10 or 10-.") from None
    return sorted(p for p in result if 1 <= p <= total)


# ---------------------------------------------------------------------------
# Run settings
# ---------------------------------------------------------------------------

@dataclass
class Options:
    """Everything that shapes a run, after resolving config and arguments."""
    config:      ConversionConfig
    render:      RenderOptions
    model_info:  catalog.ModelInfo | None
    pages:       str = "all"
    toc:         bool = False
    page_markers: bool = True
    fresh:       bool = False


def resolve_options(
    *,
    provider: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    config: dict | None = None,
    pages: str = "all",
    dpi: int | None = None,
    max_pixels: int = 3_100_000,
    grounding: str | bool = "auto",
    image_format: str = "jpeg",
    jpeg_quality: int = 90,
    prompt_path: str | Path | None = None,
    toc: bool = False,
    concurrency: int = 32,
    max_concurrency: int = 64,
    reasoning_effort: str | None = "minimal",
    max_output_tokens: int = 16384,
    verify: bool = True,
    page_markers: bool = True,
    fresh: bool = False,
    need_key: bool = True,
) -> Options:
    """Merge the user's config with explicit arguments. Raises ConfigError."""
    parse_pages(pages, 1_000_000)  # reject a bad range before any work
    cfg = settings.load_config() if config is None else config
    sel = settings.select(provider, model, cfg)
    if sel.info is not None and sel.info.vision is False:
        raise ConfigError(f"Model '{sel.model}' does not accept images. Pick another (see `ocr2md models`).")
    key = settings.resolve_api_key(sel.provider, api_key)[0] if need_key else ""
    conv = ConversionConfig(
        api_key=key, model=sel.model, base_url=sel.provider.base_url, api=sel.api,
        provider=sel.provider.name, session_header=sel.provider.session_header,
        prompt_path=Path(prompt_path) if prompt_path else None,
        concurrency=max(1, min(concurrency, max_concurrency)), max_concurrency=max(1, max_concurrency),
        reasoning_effort=reasoning_effort, max_output_tokens=max_output_tokens,
        session_id=uuid.uuid4().hex, verify=verify,
    )
    return Options(conv, _render_options(dpi, max_pixels, image_format, jpeg_quality, grounding),
                   sel.info, pages=pages, toc=toc, page_markers=page_markers, fresh=fresh)


def _render_options(dpi, max_pixels, image_format, jpeg_quality, grounding) -> RenderOptions:
    if grounding is True:
        grounding = "on"
    elif grounding is False or grounding is None:
        grounding = "off"
    grounding = str(grounding).lower()
    if grounding not in ("auto", "on", "off"):
        raise ValueError(f"grounding must be auto, on or off, not {grounding!r}.")
    fmt = image_format.lower()
    fmt = "jpeg" if fmt in ("jpg", "jpeg") else fmt
    if fmt not in ("jpeg", "png"):
        raise ValueError(f"image_format must be jpeg or png, not {image_format!r}.")
    return RenderOptions(dpi=dpi, max_pixels=max_pixels, fmt=fmt, jpeg_quality=jpeg_quality, grounding=grounding)


# ---------------------------------------------------------------------------
# Jobs: one output document each
# ---------------------------------------------------------------------------

@dataclass
class Job:
    source:   str
    units:    dict[int, tuple[str, int]]   # page_num → (file, 0-based page index)
    info:     DocumentInfo
    render:   RenderOptions
    single_image: bool = False
    partial:  Path | None = None
    records:  dict[int, PageResult] = field(default_factory=dict)
    started:  float = field(default_factory=time.perf_counter)
    error:    str | None = None            # the input could not be opened at all
    finished: float | None = None          # when its last page was done

    @property
    def page_nums(self) -> list[int]:
        return sorted(self.units)


def _check_input(path: Path) -> None:
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")
    if path.is_dir():
        raise ValueError(f"{path} is a directory. Pass its files, or use the CLI, which expands folders.")
    if path.suffix.lower() not in SUPPORTED_EXTS:
        raise ValueError(
            f"Unsupported file type '{path.suffix}' ({path.name}). Supported: "
            + ", ".join(sorted(SUPPORTED_EXTS))
        )


def _make_job(item: Input, opts: Options) -> Job:
    if isinstance(item, (str, Path)):
        path = Path(item)
        _check_input(path)
        total = page_count(path)
        if path.suffix.lower() in IMAGE_EXTS and total == 1:
            return Job(str(path), {1: (str(path), 0)}, DocumentInfo(), opts.render, single_image=True)
        info = document_info(path)
        pages = parse_pages(opts.pages, total)
        if not pages:
            raise ValueError(f"No pages selected in {path.name} ({total} pages, --pages {opts.pages}).")
        return Job(str(path), {p: (str(path), p - 1) for p in pages}, info,
                   replace(opts.render, running=info.running))
    # A list of images merged into one document, in order.
    units: dict[int, tuple[str, int]] = {}
    for p in map(Path, item):
        _check_input(p)
        for i in range(page_count(p)):
            units[len(units) + 1] = (str(p), i)
    return Job(", ".join(str(p) for p in item), units, DocumentInfo(), opts.render)


def _partial_file(job: Job, opts: Options) -> Path:
    """Resume file in the cache directory, keyed by the input files and settings."""
    h = hashlib.sha256()
    for f in sorted({u[0] for u in job.units.values()}):
        st = os.stat(f)
        h.update(f"{os.path.abspath(f)}|{st.st_size}|{st.st_mtime_ns}".encode())
    c, r = opts.config, job.render
    h.update(f"{c.provider}|{c.model}|{r.max_pixels}|{r.dpi}|{r.fmt}|{r.jpeg_quality}|{r.grounding}".encode())
    h.update(load_prompt(c.prompt_path).encode())
    return settings.cache_dir() / "partials" / f"{h.hexdigest()[:24]}.jsonl"


def _load_partial(path: Path) -> dict[int, PageResult]:
    records: dict[int, PageResult] = {}
    if not path.exists():
        return records
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = PageResult.model_validate_json(line)
        except ValueError:
            continue  # a torn last line after a crash
        records[rec.page_num] = rec  # later lines win (a retry replaces a failure)
    return records


def _append_partial(path: Path, result: PageResult) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(result.model_dump_json() + "\n")


# ---------------------------------------------------------------------------
# Per-page context sent with the image
# ---------------------------------------------------------------------------

def _page_context(info: DocumentInfo, page_num: int, page: PageInput) -> str:
    lines: list[str] = []
    starting = info.outline.get(page_num, [])
    if starting:
        lines.append(
            "The PDF bookmarks list these headings as starting on this page. Use them to "
            "pick heading levels (level 1 = #, level 2 = ##, …); transcribe the text as printed:"
        )
        lines += [f"- level {lvl}: {title}" for lvl, title in starting[:12]]
    if page.margin:
        lines.append(
            "Text in the page margins, probably running headers, footers or page numbers. "
            "Omit these lines unless the image shows they are part of the content:"
        )
        lines += [f"- {m}" for m in page.margin]
    if page.links:
        lines.append("Hyperlinks on this page. Write each anchor text as a Markdown link to its URL:")
        lines += [f"- {text[:120]} → {uri}" for text, uri in page.links[:20]]
    return "\n".join(lines)


_RETRY_HINT = (
    "\n\nIMPORTANT: a previous transcription of this page was rejected: {problems}. "
    "Transcribe every line of text on the page, including all table rows and columns, "
    "exactly once, and stop at the end of the page."
)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

@dataclass
class _Run:
    config:        ConversionConfig
    client:        object
    endpoint:      object
    system_prompt: str
    throttler:     AdaptiveThrottler
    state:         RunState


async def _convert_one(run: _Run, page_num: int, page: PageInput, info: DocumentInfo) -> PageResult:
    """Request, check, and if needed redo one page. Never raises except FatalAPIError."""
    if page.kind == BLANK:
        return PageResult(page_num=page_num, content="<!-- blank page -->", kind=BLANK)

    started = time.monotonic()
    user_text = build_user_text(page.text, _page_context(info, page_num, page))
    usage = Usage()
    attempts = 0

    async def attempt(text: str) -> tuple[Reply, quality.Assessment]:
        nonlocal attempts
        reply, n = await request_markdown(
            page.image, text, run.config,
            client=run.client, endpoint=run.endpoint, system_prompt=run.system_prompt,
            mime_type=page.mime, throttler=run.throttler, state=run.state,
        )
        attempts += n
        usage.add(reply.usage)
        reply.text = quality.clean(reply.text)
        reference = page.text if page.kind == DIGITAL else ""
        return reply, quality.assess(reply.text, reference, reply.truncated)

    try:
        reply, check = await attempt(user_text)
        if check.severe and run.config.verify:
            logger.info("Page %d redone: %s", page_num, "; ".join(check.issues))
            reply2, check2 = await attempt(user_text + _RETRY_HINT.format(problems="; ".join(check.issues)))
            if check2.score > check.score:
                reply, check = reply2, check2
    except FatalAPIError:
        raise
    except Exception as exc:
        logger.warning("Page %d failed: %s", page_num, exc)
        result = failed_result(page_num, str(exc) or type(exc).__name__)
        result.kind, result.attempts = page.kind, attempts
        return result

    content = reply.text
    if reply.truncated:
        content += "\n\n<!-- TRUNCATED: model output limit reached -->"
    return PageResult(
        page_num=page_num, content=content, truncated=reply.truncated,
        kind=page.kind, grounded=bool(page.text), issues=check.issues,
        attempts=attempts, seconds=round(time.monotonic() - started, 2),
        margin=page.margin, **usage_fields(usage),
    )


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


async def _run_jobs(jobs: list[Job], opts: Options, show_progress: bool) -> None:
    """Convert the remaining pages of all jobs through one client and one throttler."""
    work = [(j, p) for j in jobs for p in j.page_nums
            if p not in j.records or j.records[p].failed]
    if not work:
        return
    config = opts.config
    endpoint = make_endpoint(config)
    system_prompt = load_prompt(config.prompt_path)
    throttler = AdaptiveThrottler(initial=min(config.concurrency, len(work)), max_cap=config.max_concurrency)
    loop = asyncio.get_running_loop()
    cpu_workers = max(1, min(os.cpu_count() or 4, 8, len(work)))
    failed = 0
    only_images = all(j.single_image for j in jobs)

    with ExitStack() as stack:
        progress = stack.enter_context(_make_progress()) if show_progress else None
        label = Path(jobs[0].source).name if len(jobs) == 1 else f"{len(jobs)} files"
        task_id = progress.add_task(label[:40], total=len(work), conc=throttler.current, failed=0) if progress else None

        async with make_client(config.max_concurrency) as client:
            # Rendering is CPU-bound and JPEG encoding holds the GIL, so document pages
            # are rendered in worker processes. Plain image files only need a read.
            if len(work) > 1 and not only_images:
                pool = stack.enter_context(ProcessPoolExecutor(max_workers=cpu_workers))
            else:
                pool = stack.enter_context(ThreadPoolExecutor(max_workers=cpu_workers, thread_name_prefix="render"))
            run = _Run(config, client, endpoint, system_prompt, throttler, RunState())

            async def process(job: Job, page_num: int) -> None:
                nonlocal failed
                path, index = job.units[page_num]
                async with throttler.slot():
                    try:
                        page = await loop.run_in_executor(pool, load_page, path, index, job.render)
                    except Exception as exc:  # e.g. a corrupted page; keep the rest going
                        logger.warning("%s page %d could not be rendered: %s", job.source, page_num, exc)
                        result = failed_result(page_num, f"render failed: {exc}")
                    else:
                        result = await _convert_one(run, page_num, page, job.info)
                job.records[page_num] = result
                if len(job.records) == len(job.units):
                    job.finished = time.perf_counter()
                if job.partial is not None:
                    _append_partial(job.partial, result)
                failed += result.failed
                if progress is not None:
                    progress.update(task_id, advance=1, conc=throttler.current, failed=failed)

            tasks = [asyncio.ensure_future(process(j, p)) for j, p in work]
            try:
                await asyncio.gather(*tasks)
            except BaseException:
                # Fatal error (bad key, bad model…): stop everything else cleanly.
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise


def _finish(job: Job, opts: Options) -> ConvertedDocument:
    c = opts.config
    if job.error is not None:
        return ConvertedDocument(source=job.source, model=c.model, provider=c.provider,
                                 markdown="", pages=[], error=job.error)
    pages = [job.records[p] for p in job.page_nums if p in job.records]
    failed = [r.page_num for r in pages if r.failed]
    if job.single_image and pages:
        markdown = pages[0].content
    else:
        markdown = assemble(pages, toc=opts.toc, page_markers=opts.page_markers)
    if job.partial is not None and not failed:
        job.partial.unlink(missing_ok=True)
    return ConvertedDocument(
        source=job.source, model=c.model, provider=c.provider, markdown=markdown,
        pages=pages, failed_pages=failed,
        seconds=round((job.finished or time.perf_counter()) - job.started, 2),
        usage=UsageTotals(
            requests=sum(p.attempts for p in pages),
            input_tokens=sum(p.input_tokens for p in pages),
            cached_tokens=sum(p.cached_tokens for p in pages),
            output_tokens=sum(p.output_tokens for p in pages),
            reasoning_tokens=sum(p.reasoning_tokens for p in pages),
        ),
        cost_usd=_cost(opts.model_info, pages),
    )


def _cost(info: catalog.ModelInfo | None, pages: list[PageResult]) -> float | None:
    if info is None or info.price_in is None or info.price_out is None:
        return None
    cached_price = info.price_cached if info.price_cached is not None else info.price_in
    total = 0.0
    for p in pages:
        total += (p.input_tokens - p.cached_tokens) * info.price_in
        total += p.cached_tokens * cached_price
        total += p.output_tokens * info.price_out
    return round(total / 1e6, 6)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def convert_many(
    inputs: Sequence[Input],
    *,
    show_progress: bool = True,
    **kwargs,
) -> list[ConvertedDocument]:
    """Convert several inputs, each into its own document, sharing one connection
    pool and one concurrency limit (faster than one call per file: no ramp-up and
    no tail per file).

    Accepts the keyword arguments of :func:`convert_document`.
    """
    opts = kwargs.pop("_options", None) or resolve_options(**kwargs)
    jobs = []
    for item in inputs:
        try:
            jobs.append(_make_job(item, opts))
        except Exception as exc:  # unreadable or corrupt file: report it, convert the rest
            name = str(item) if isinstance(item, (str, Path)) else ", ".join(map(str, item))
            jobs.append(Job(name, {}, DocumentInfo(), opts.render, error=str(exc) or type(exc).__name__))
    for job in jobs:
        if len(job.units) > 1:
            job.partial = _partial_file(job, opts)
            if opts.fresh:
                job.partial.unlink(missing_ok=True)
            done = _load_partial(job.partial)
            job.records = {p: r for p, r in done.items() if p in job.units}
    if show_progress:
        total = sum(len(j.units) for j in jobs)
        resumed = sum(1 for j in jobs for r in j.records.values() if not r.failed)
        extra = f" | resuming, {resumed} done" if resumed else ""
        _console.print(f"[bold]ocr2md[/bold] | {total} pages | {opts.config.provider} / {opts.config.model}{extra}")
    await _run_jobs(jobs, opts, show_progress)
    return [_finish(j, opts) for j in jobs]


async def convert_document(input: Input, *, show_progress: bool = True, **kwargs) -> ConvertedDocument:
    """Convert one document, one image, or a list of images merged in order.

    Keyword arguments (all optional; defaults come from the user's config):

    provider, model, api_key, config
        Where to send the pages. ``api_key`` is for programmatic use; otherwise the key
        comes from the environment, the OS credential store or the config file.
        ``config`` is a parsed config dict (default: the user's config file).
    pages
        ``"all"``, ``"1-50"``, ``"1,5,10"``, ``"10-"``.
    max_pixels, dpi, image_format, jpeg_quality
        Rendering: pixel budget per page (default 3.1 MP, what muse-spark reads),
        or a fixed DPI; JPEG (default) or PNG.
    grounding
        ``"auto"`` sends the text layer of born-digital pages, ``"on"`` also a scan's
        OCR layer, ``"off"`` only the image.
    verify
        Check each page and redo it once when text was skipped, the output loops or
        is truncated.
    toc, page_markers, prompt_path
        Output shape and custom transcription rules.
    concurrency, max_concurrency, reasoning_effort, max_output_tokens
        Request tuning.
    fresh
        Ignore saved progress from an earlier interrupted run.
    """
    doc = (await convert_many([input], show_progress=show_progress, **kwargs))[0]
    if doc.error is not None:
        raise ValueError(f"Cannot convert {doc.source}: {doc.error}")
    return doc


def convert_document_sync(input: Input, **kwargs) -> ConvertedDocument:
    """Blocking :func:`convert_document`. Call it under ``if __name__ == "__main__":``."""
    return asyncio.run(convert_document(input, **kwargs))


def convert_many_sync(inputs: Sequence[Input], **kwargs) -> list[ConvertedDocument]:
    """Blocking :func:`convert_many`."""
    return asyncio.run(convert_many(inputs, **kwargs))


# ---------------------------------------------------------------------------
# Estimate (dry run)
# ---------------------------------------------------------------------------

def estimate(inputs: Sequence[Input], **kwargs) -> list[dict]:
    """Pages, page kinds, expected tokens and cost per input, without calling the API.

    Token figures are calibrated on muse-spark: ~2,300 prompt tokens (cached after
    the first page), one image token per ~784 pixels up to ~4,040, the text layer at
    ~4 characters per token, and output of ~0.3 tokens per text-layer character.
    """
    opts = kwargs.pop("_options", None) or resolve_options(need_key=False, **kwargs)
    info = opts.model_info
    out = []
    for item in inputs:
        job = _make_job(item, opts)
        kinds: dict[str, int] = {}
        tin = tcached = tout = 0
        for n, page_num in enumerate(job.page_nums):
            path, index = job.units[page_num]
            facts = page_facts(path, index, job.render)
            kinds[facts["kind"]] = kinds.get(facts["kind"], 0) + 1
            if facts["kind"] == BLANK:
                continue
            image = min(catalog.MAX_IMAGE_TOKENS, facts["pixels"] // catalog.PIXELS_PER_IMAGE_TOKEN)
            text = facts["grounding_chars"] // 4
            tin += catalog.PROMPT_TOKENS + image + text + 60
            tcached += catalog.PROMPT_TOKENS if n else 0
            chars = facts["text_chars"]
            tout += int(chars * catalog.OUTPUT_TOKENS_PER_CHAR) if chars else catalog.DEFAULT_OUTPUT_TOKENS
        cost = None
        if info is not None and info.price_in is not None and info.price_out is not None:
            cp = info.price_cached if info.price_cached is not None else info.price_in
            cost = round(((tin - tcached) * info.price_in + tcached * cp + tout * info.price_out) / 1e6, 4)
        out.append({
            "input": job.source, "pages": len(job.units), "kinds": kinds,
            "est_input_tokens": tin, "est_cached_tokens": tcached, "est_output_tokens": tout,
            "est_cost_usd": cost, "model": opts.config.model, "provider": opts.config.provider,
        })
    return out
