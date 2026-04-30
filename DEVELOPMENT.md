# pdf_to_md — Developer Guide

Technical documentation for maintaining, extending, or forking the project.

---

## Architecture overview

```
User input (PDF or image)
    ↓
[API] convert_sync / convert
    ↓
[_run_pdf / _run_images]  ← dispatcher
    ├─→ [Rasteriser]      (PDF → JPEG/PNG bytes, in dedicated CPU thread pool)
    ├─→ [Extractor]       (PDF text layer → grounding, lazy import, optional)
    ├─→ [AdaptiveThrottler]  (concurrency control)
    └─→ [converter.convert_page]  (async OpenRouter HTTP call)
    ↓
[Assembler]  (PageResult[] → single Markdown string)
    ↓
Output (Markdown string ± file written)
```

### Key design principles

1. **Rasterisation outside the concurrency slot** — PDF rendering (CPU-bound) happens in a dedicated thread pool, not while holding an API permit. This prevents CPU work from blocking other requests.

2. **Dedicated CPU thread pool** — `_run_pdf` creates a `ThreadPoolExecutor(max_workers=min(CPU, 8))` exclusively for rasterisation. This caps local CPU usage independently of API concurrency, preventing machine saturation on large PDFs.

3. **Thread-safe rasterisation** — each worker thread opens its own `fitz.Document`. The document object is never shared across threads, eliminating race conditions.

4. **Adaptive concurrency** — starts with `initial = len(items)` (fire everything at once) and automatically reduces on 429s, then probes upward during clean periods. No manual tuning.

5. **Async-first, sync wrapper** — the core pipeline is async (`convert()` and `_run_pdf()` / `_run_images()`). `convert_sync()` wraps it with `asyncio.run()`.

6. **Resume safety** — each completed page is appended to a `.md.partial` file immediately. Allows crash recovery without re-processing.

7. **Lazy imports** — `pymupdf4llm` is only imported when `grounding=True`. Vision-only workflows never load it, reducing startup time and memory footprint.

8. **Two entry points, one code path** — `convert()` and `convert_sync()` call the same underlying async functions; input type (PDF, single image, list) is detected once and dispatched to the appropriate runner.

---

## Module structure

### `__init__.py`
Exports the public API: `convert`, `convert_sync`, `parse_pages`, plus `ConversionConfig`, `PageResult`, and `AdaptiveThrottler` for advanced users.

### `cli.py`
**~120 lines**

CLI entry point. Thin wrapper over `convert_sync()` — contains zero conversion logic.

Built with [Typer](https://typer.tiangolo.com/). Registered as `pdf2md` command via `[project.scripts]` in `pyproject.toml`:

```toml
[project.scripts]
pdf2md = "pdf_to_md.cli:app"
```

**Responsibilities:**
- Parse and validate CLI arguments
- Map CLI flags to `convert_sync()` parameters
- Handle errors and print friendly messages to stderr
- Print Markdown to stdout when no `-o` is given

**What it intentionally does NOT do:**
- Any conversion logic — that all lives in `api.py`
- Any direct file I/O beyond what `convert_sync()` already handles

**stdout vs. stderr design:**
- Progress bar always goes to stderr (via `rich.Console(stderr=True)` in `api.py`)
- Markdown output goes to stdout
- Error messages go to stderr via `typer.echo(..., err=True)`
- When stdout is being piped, progress is suppressed automatically

**To extend the CLI**, add new `typer.Option` parameters that map to existing (or new) `convert_sync()` parameters. No other changes needed.

### `api.py`
**~280 lines**

Main entry point. Contains:
- `convert()` / `convert_sync()` — unified public API
- `_run_pdf()` — PDF conversion pipeline (rasterise in dedicated executor, then process via throttler)
- `_run_images()` — image batch pipeline (read in executor, then process via throttler)
- Helpers: `parse_pages()`, `_resolve_credentials()`, `_already_converted()`, `_append_page()`, `_parse_partial()`, `_make_progress()`

**Critical decisions:**
- Rasterisation runs in `loop.run_in_executor(cpu_pool, _rasterise, page_num)` using a dedicated `ThreadPoolExecutor` capped at `min(os.cpu_count(), 8)` workers. This separates CPU load from API concurrency.
- Text extraction (grounding) also runs inside `_rasterise` in the same CPU pool, but only when `config.grounding` is `True`.
- `await throttler.maybe_probe_up()` is called after every success to gradually recover concurrency during clean periods
- Partial file is written immediately after each page to enable resume

### `converter.py`
**~190 lines**

Low-level API interaction. Contains:
- `convert_page()` — main worker function; accepts pre-rendered image bytes and calls OpenRouter
- `_call_with_retry()` — exponential backoff (2s, 4s, 8s) on retryable errors
- `_call_api()` — constructs the OpenRouter request payload and handles HTTP errors
- `RateLimitError` exception — signals HTTP 429 so the throttler can adjust

**Key details:**
- Detects 429s and raises `RateLimitError` (caller notifies throttler)
- Retry logic distinguishes fatal errors (401, 402, 404) from retryable ones (429, 500, 502, 503, 504, timeouts)
- **Prompt loading:** `_load_prompt()` reads the prompt from disk on every API call. Priority: `config.prompt_path` → `prompt.md` in project root. Raises `FileNotFoundError` if neither exists.
- **Grounding injection:** if `grounding_text` is provided and the prompt contains `{grounding}`, it is replaced with the extracted text layer.
- Base64-encoded images are sent in the request payload

### `throttle.py`
**~180 lines**

Real-time adaptive concurrency controller. Custom asyncio-compatible semaphore with dynamic permit management.

**Algorithm:**
- `initial` = concurrency cap to start with (typically = number of items)
- On HTTP 429: `cap = max(MIN, int(cap * (1 - STEP_DOWN)))`  — each cut is aggressive (40% reduction)
- After `PROBE_INTERVAL` seconds (8s) with zero 429s: `cap += int(max_cap * STEP_UP_PCT)` — cautious recovery (10% of max)
- Floor: `MIN_CONCURRENCY = 4`
- Ceiling: never exceed `initial` value

**Public interface:**
- `slot()` — async context manager: `async with throttler.slot(): await api_call()`
- `record_429()` — non-blocking, thread-safe; called from `converter.py` on HTTP 429
- `maybe_probe_up()` — call after successful completions to give throttler a chance to grow
- `current` property — read the current cap at any time

**Implementation details:**
- Custom queue-based semaphore (not `asyncio.Semaphore`) because we need to forcibly reduce permits — `asyncio.Semaphore.release()` only increases, never decreases
- `_waiters` deque stores coroutines waiting for a permit
- `_lock` serialises adjustments to `_cap` and `_value`
- 429 events tracked in a sliding window; window is pruned by `_prune()` called from `record_429()` and `maybe_probe_up()`

### `prompts.py`
**~100 lines**

Prompt templates. Two families:

1. **PDF conversion** (`SYSTEM_PROMPT`, `build_prompt()`)
   - For technical manuals, datasheets, academic papers, etc.
   - Instructions include: preserve hierarchy, use Markdown tables, fenced code blocks, LaTeX for math, `[FIGURE: ...]` for diagrams, footnotes

2. **Generic OCR** (`OCR_SYSTEM_PROMPT`, `build_ocr_prompt()`)
   - For arbitrary images without PDF context
   - Simpler prompt, same output format

Both prompts mention academic/technical documents generically, no embedded-systems bias.

**To modify:**
- Edit the `_USER_PROMPT_*` or `_OCR_USER_PROMPT` strings directly
- `build_prompt(grounding_text)` returns the final prompt with grounding text injected

### `rasterizer.py`
**~60 lines**

PyMuPDF wrapper. Thread-safe PDF page rasterisation.

- `get_page_count()` — count pages in a PDF
- `get_page_image()` — render a page at a given DPI, normalize rotation, return image bytes (JPEG or PNG)
- `get_page_dimensions()` — return page size in points

**Important changes:**
- `get_page_image()` now accepts `fmt` ("jpeg" or "png") and `quality` (1-100 for JPEG)
- Each call opens its own `fitz.Document` — fully thread-safe, no shared state
- Rotation is corrected so content is always upright before rendering
- JPEG output produces significantly smaller payloads than PNG (~60–80% reduction)

### `extractor.py`
**~20 lines**

Lazy text-layer extractor. Uses `pymupdf4llm` only when grounding is enabled.

- `extract_page_markdown()` — returns the text layer as Markdown (or empty string if no text layer / import fails)

The `import pymupdf4llm` happens inside the function, not at module load time. If the package is not installed, the function gracefully returns `""`.

### `assembler.py`
**~50 lines**

Assembles converted pages into a final document.

- `assemble()` — takes a list of `PageResult` objects, sorts by page number, joins with `\n\n---\n\n`, and optionally prepends a table of contents
- `_build_toc()` — extracts headings from the assembled Markdown and builds a nested list
- `_to_anchor()` — converts heading text to GitHub-style anchor links

### `models.py`
**~25 lines**

Pydantic models:
- `ConversionConfig` — holds all configuration for a conversion run (PDF path, model, API key, DPI, image format, JPEG quality, prompt path, etc.)
- `PageResult` — output of a single page conversion (page number, content, failed flag)

### `prompt.md` (project root)
**User-editable**

The entire LLM behaviour is driven by this file. It is read fresh on every API call, so edits take effect immediately without restarting the process.

**Resolution order:**
1. `config.prompt_path` (CLI: `--prompt`, Python: `prompt_path=`)
2. `prompt.md` in the project root (same directory as `pyproject.toml`)

If neither exists, `converter.py` raises `FileNotFoundError`.

**Grounding placeholder:**
If the prompt contains the literal string `{grounding}` and `grounding=True` is set, the extracted text layer is substituted in place of that token. This allows custom prompts to decide exactly where and how grounding context appears.

**Prompt design tips:**
- Keep the prompt in English for best results with most vision LLMs
- Include explicit negative examples (what NOT to do) to reduce hallucinated "corrections"
- For complex diagrams that Mermaid cannot represent, instruct the model to output `[DIAGRAM: <description>]` instead
- The prompt is the entire user message; the system message is a minimal fallback (`_SYSTEM_PROMPT` in `converter.py`)

---

## Adding a new model

No code changes needed. Just pass the model ID to `convert_sync()`:

```python
md = convert_sync("doc.pdf", model="new-model/name-id")
```

The model must support vision (image input) via OpenRouter's API.

---

## Adding a new output format

1. Create a new assembler, e.g., `assembler_html.py` with a function `assemble_html(results) → str`
2. Add it as an option in `convert()`:
   ```python
   output_format: str = "markdown"  # or "html", "json", etc.
   ```
3. Call the appropriate assembler before returning

Currently only Markdown is supported; HTML/JSON/etc. would be straightforward.

---

## Adding retries for transient errors

The retry logic is in `converter.py` in `_call_with_retry()`. To add more retries or change backoff:

```python
# Current
_RETRY_DELAYS = [2, 4, 8]  # 3 attempts

# More aggressive
_RETRY_DELAYS = [1, 2, 4, 8, 16]  # 5 attempts
```

Or use an exponential formula:

```python
delays = [2 ** i for i in range(5)]  # [1, 2, 4, 8, 16]
```

---

## Tuning the adaptive throttler

Knobs in `throttle.py`:

```python
MIN_CONCURRENCY = 4      # never go below 4 slots
STEP_DOWN       = 0.40   # cut to 60% on each 429
STEP_UP_PCT     = 0.10   # grow by 10% of max_cap
WINDOW_SECS     = 8.0    # sliding window for 429 events
PROBE_INTERVAL  = 8.0    # wait this long before probing up
```

**Tuning guide:**
- `STEP_DOWN = 0.40`: aggressive (fast convergence) vs. `0.10`: conservative (more stable)
- `STEP_UP_PCT = 0.10`: slow recovery vs. `0.30`: fast recovery
- `WINDOW_SECS = 8`: short window means quick reaction to changes vs. `30`: dampen noise
- `PROBE_INTERVAL = 8`: frequent probes vs. `30`: less frequent

For testing, temporarily lower all values:

```python
MIN_CONCURRENCY = 2
STEP_DOWN       = 0.50
STEP_UP_PCT     = 0.20
WINDOW_SECS     = 5.0
PROBE_INTERVAL  = 5.0
```

---

## Testing

### Unit tests

Currently minimal. To add tests:

```bash
pip install pytest pytest-asyncio
pytest tests/
```

**Recommended test structure:**
- `tests/test_prompts.py` — verify prompts don't have embedded-system bias
- `tests/test_throttle.py` — test shrink/grow logic, floor/ceiling
- `tests/test_assembler.py` — verify Markdown assembly, TOC generation
- `tests/test_converter.py` — mock OpenRouter API, test retry logic
- `tests/test_rasterizer.py` — verify thread-safe rendering, JPEG/PNG output

### Integration tests

Full end-to-end tests with a real (or mocked) PDF and OpenRouter API:

```python
def test_pdf_to_markdown():
    md = convert_sync("test_pdf.pdf", output_path=None)
    assert "<!-- page 1 -->" in md
    assert len(md) > 0
```

---

## Debugging

### Enable logging

```python
import logging

logging.basicConfig(level=logging.DEBUG)
md = convert_sync("doc.pdf")
```

Logs from `converter.py` and `throttle.py` will show:
- `[DEBUG]` — 429 events, page details
- `[WARNING]` — concurrency shrinks
- `[INFO]` — concurrency probes upward

### Partial file inspection

A `.md.partial` file is human-readable:

```markdown
<!-- page 1 -->

<Markdown content for page 1>

---

<!-- page 2 -->

<Markdown content for page 2>
```

If a page failed:

```markdown
<!-- CONVERSION_FAILED page 5 -->
```

### Check API quotas

Visit [openrouter.ai](https://openrouter.ai) dashboard to see:
- Current credits
- Usage graphs
- Per-model costs

---

## Performance notes

### Memory

- Each page is rasterised to JPEG in memory (~50–100 KB per page at 150 DPI / quality 85)
- Dedicated CPU thread pool is capped at `min(os.cpu_count(), 8)` workers
- For huge PDFs, the CPU pool prevents unbounded memory growth from parallel rasterisation

**Mitigation:** reduce `dpi`, lower JPEG quality, or process in chunks

### CPU

Rasterisation is CPU-bound and runs in a dedicated thread pool, not blocking the async loop. The pool size is intentionally limited to avoid saturating the host machine.

### Network

OpenRouter is geographically distributed. Latency is typically 0.5s–2s per request.

JPEG payloads are 60–80% smaller than PNG, which noticeably reduces upload time and can lower latency on slower connections.

---

## Common pitfalls

### 1. Forgetting to call `await throttler.maybe_probe_up()`

The throttler won't recover concurrency if you don't give it a chance. Always call after a successful conversion.

### 2. Using `asyncio.Semaphore` instead of custom throttler

`asyncio.Semaphore.release()` only increases; it can't forcibly reduce permits. This project uses a custom semaphore to support real-time cap reduction.

### 3. Not prune the 429 window

If you don't remove old events from the sliding window, the throttler will keep reacting to events that are no longer relevant. Call `_prune()` regularly.

### 4. Blocking calls inside `async with throttler.slot()`

If you do CPU work inside the slot, you waste an API permit. All CPU work should happen in `loop.run_in_executor()` *before* acquiring the slot.

### 5. Writing to partial file asynchronously

The current code appends to `.md.partial` synchronously in the main thread (blocking). This is intentional — we want to guarantee the page is on disk before the task is marked complete. Don't make it async without careful thought.

### 6. Sharing `fitz.Document` across threads

`fitz.Document` is **not thread-safe**. The current code opens a new document inside each `_rasterise` call. Never refactor this to share a single document object across the thread pool.

---

## Extending the module

### Add a new LLM provider

1. Create `converter_anthropic.py` or similar
2. Implement the same `convert_page()` interface
3. Update `convert()` in `api.py` to accept a `provider` parameter:
   ```python
   if provider == "openrouter":
       result = await converter.convert_page(...)
   elif provider == "anthropic":
       result = await converter_anthropic.convert_page(...)
   ```

### Add caching

Cache pages by hash (PDF + page number + DPI + model + image_format) to avoid re-converting identical pages:

```python
import hashlib

cache_key = hashlib.sha256(
    f"{pdf_path}:{page_num}:{dpi}:{model}:{image_format}".encode()
).hexdigest()

if cache_key in disk_cache:
    return disk_cache[cache_key]
```

### Add streaming output

Instead of buffering all pages in memory, stream them to a file as they complete:

```python
async def stream_to_file(output_path, results_iter):
    async for result in results_iter:
        output_path.write_text(result.content, mode='a')
```

---

## Code style

- **Python:** 3.12+, type hints everywhere, no black magic
- **Async:** prefer `async with` for resource management, use `asyncio.Lock` for synchronisation
- **Errors:** raise specific exceptions (`FatalAPIError`, `RateLimitError`, `FileNotFoundError`, `ValueError`)
- **Logging:** use the `logging` module, not `print()`
- **Tests:** pytest, async tests use `pytest-asyncio`

---

## Release checklist

1. Update version in `pyproject.toml`
2. Update `CHANGELOG.md` (if it exists)
3. Run tests: `pytest`
4. Run linter: `ruff check pdf_to_md/`
5. Build: `python -m build`
6. Publish: `twine upload dist/*`
7. Tag release: `git tag v1.2.3 && git push --tags`

---

## License

[Your license here]
