# Development

For contributors. User documentation is in [README.md](README.md); security rules in [SECURITY.md](SECURITY.md).

## Setup and checks

```bash
uv sync --group dev
uv run pytest -q             # no network, no API key needed
uv run ruff check ocr2md tests bench
uv tool install --force .    # install the CLI as users run it
```

| Test file | Covers |
|---|---|
| `test_cli.py` | Command contract: default command, stdout/file/folder outputs, JSON summaries, skip/overwrite, exit codes (usage errors are 1, never 2), dry run, `auth`, `config`, `models`, `doctor`, `guide`. |
| `test_settings.py` | Provider and model selection, API routing per model, key lookup order, HTTPS rule, custom providers, config round trip, masking. |
| `test_pipeline.py` | Resume from the cache, `--fresh`, fatal errors, several documents in one run, merged images, a bad input failing alone, estimates, text-only models refused. |
| `test_converter.py` | Request shape for Responses and Chat Completions, headers, usage parsing, truncation, error mapping (a 400 is fatal only before any page succeeded), retries. |
| `test_document.py` | Pixel budget, rotation, page kinds, blank pages, running-head detection, garbled text layers. |
| `test_quality.py` | Coverage, repetition (dot leaders are not one), table check, LaTeX/text-layer normalization, cleanup. |
| `test_assembler.py` | Paragraphs, hyphenation, floated figures and footnotes across page breaks, tables across pages, running heads, code blocks, TOC anchors. |
| `test_throttle.py` | Adaptive concurrency. |

Live checks are not in the suite (they cost money). Before a release: `ocr2md doctor --live`, and the benchmark below.

## Layout

```
ocr2md/
  cli.py        commands; output files and JSON summaries; exit codes
  api.py        public API; options; jobs (one per output document); runner; resume; estimates
  settings.py   config file, providers, model selection, API keys (env, OS credential store)
  catalog.py    built-in providers and the opencode Go model table (API, images, prices)
  document.py   local page work: rendering, text layer, running heads, page kinds, blank pages
  converter.py  one request: Responses or Chat Completions payloads, parsing, errors, retries
  quality.py    page checks and word normalization (shared with the benchmark)
  assembler.py  page stitching, running-head removal, table of contents
  throttle.py   adaptive concurrency
  prompt.md     transcription rules (system prompt)
  guide.md      `ocr2md guide`: usage guide for AI agents
bench/run.py    accuracy / speed / token benchmark
```

## Pipeline

```
inputs (files, folders expanded by the CLI)
  → resolve_options(): config file + arguments → provider, model, API, key, render settings
  → one Job per output document (a document, an image, or merged images);
    document_info(): bookmarks, running-head signatures; resume records from the cache
  → _run_jobs(): all remaining pages of all jobs through ONE http client, ONE adaptive
    throttler and ONE process pool:
        load_page() in a worker: render to the pixel budget, text layer, kind, links, margins
        → blank? done.  else request_markdown() with retries
        → quality.clean() + quality.assess(); severe → one more request, keep the better
        → record (and append to the resume file)
  → _finish(): assemble() (running heads, stitching, TOC), usage totals, cost
```

The CLI converts folders in batches of about 300 pages (outputs are written after each batch), so memory stays bounded and an interruption loses little.

## Wire formats

| API | System prompt | Image | Limits | Truncation | Usage |
|---|---|---|---|---|---|
| Chat Completions | `messages[0]` system | `image_url` data URL | `max_tokens` | `finish_reason == "length"` | `prompt_tokens`, `prompt_tokens_details.cached_tokens`, `completion_tokens` |
| Responses | `instructions` | `input_image` data URL | `max_output_tokens`, `store: false`, `reasoning.effort` (opencode) | `status == "incomplete"` | `input_tokens`, `input_tokens_details.cached_tokens`, `output_tokens` |

Both use `temperature: 0`. The system prompt is identical for every page and goes first, so prefix caching works; everything per page (image, hints, text layer) is in the user turn.

The URL is `base_url` + `/responses` or `/chat/completions`. The API of a model comes from the provider's model table (`catalog.py`, overridable in the config), then from opencode family prefixes (`muse-spark`, `gpt-`, `grok-` → Responses), then from the provider default. Models on other APIs (opencode's Anthropic Messages endpoint, Google) are refused with a clear message.

Requests carry `User-Agent: ocr2md/<version>`. Requests to opencode also carry `x-opencode-session` (one id per run): opencode Go rejects requests without it (400 `MissingSessionID`), and it keeps a run on one backend so the system prompt stays cached.

## Error handling

| Condition | Behaviour |
|---|---|
| 401, 402, 403, 404 | `FatalAPIError`: the run stops, exit 3. |
| 400 / 413 / 422 before any page succeeded | `FatalAPIError` (request shape or model is wrong). |
| 400 / 413 / 422 after a success | Only that page fails (content filter, oversized image). |
| 429 | Retried; throttler notified; `Retry-After` honoured (≤ 60 s). |
| 408, 409, 5xx, 529, transport errors, empty content | Retried with backoff `[2, 4, 8, 16, 30]` s. |
| Still failing | Page `failed` with `error`; the run continues; exit 2. |
| Input cannot be opened | That input is reported `failed`; others continue; exit 2 in batches, 1 for a single input. |

## Design decisions

- **Free-form Markdown, no JSON envelope.** Markdown and LaTeX inside JSON strings double every backslash, cost tokens and invite escaping errors, and constrained decoding tends to hurt long transcriptions. Strictness comes from local checks and a targeted retry.
- **The text layer is a hint, not the answer.** Exact characters, unreliable order, no structure, sometimes junk (duplicated blocks, accessibility speech, hidden OCR). The image stays the source of truth. Off for `ocr-layer` pages in `auto`: someone else's OCR can be wrong in ways the model would copy.
- **Coverage uses 3+ character tokens.** Math variables tokenize differently in the text layer (`Rn−1`) and in LaTeX (`R_{n-1}`); short tokens produced false alarms (70 of 150 math-heavy book pages before, 0 after).
- **Running heads** are detected in the text layer (lines repeated, digits folded, in the top/bottom 12% of ≥ 30% of sampled pages), removed from the grounding text and the coverage reference, listed to the model as margin lines, and removed again at assembly if the model kept them.
- **Configuration**: one user-level TOML file; keys from the environment or the OS credential store; nothing from the working directory; keys bound to their provider and to HTTPS. See SECURITY.md.
- **Agents first**: summaries instead of content on stdout when writing files, distinct exit codes, no prompts without a terminal, `--json` everywhere, `--dry-run`, idempotent folder runs, `ocr2md guide`.

## Benchmark

`bench/run.py` scores settings against a corpus of real pages (format in its docstring). Each entry points at a page of its original document, so document-level steps behave as in production.

```bash
uv run python bench/run.py CORPUS OUT --rows --config base --config vision grounding=off --config lowres max_pixels=1500000
```

Scores are word multisets after `quality.normalize_words`: recall (skipped text), precision (invented text), numbers (tokens with digits) and order. muse-spark at `temperature: 0` is deterministic on simple pages, so small differences are real, but one page can swing an average.

Findings behind the defaults (October 2026, muse-spark-1.3-contributor):

- Image tokens grow with pixels (about one per 784 px) up to ~4,040, about 3.1 MP; beyond that the model downscales. Hence the pixel budget instead of a fixed DPI.
- Grounding: no change on clean text pages; clear gains on dense tables, diagrams full of numbers and small print.
- `reasoning`: `low` doubled output tokens and latency without gains; omitting it was worse.
- PNG vs JPEG q90, and 1.5–3.1 MP: no measurable difference on the corpus.
- Throughput is bound by provider output speed (~800 tokens/s aggregate when quiet), not by sessions; a shared session enables prompt caching (~2,300 cached tokens per page).
- Starting at 32 parallel requests instead of 16 cut a 30-page document from 18.6 s to 12.1 s.

## Gotchas

- **Typer vendors click** in recent versions: do not `import click`. Use `typer.*` and the helpers in `cli.py`.
- **click exits 2 on usage errors**, which is our "pages failed" code; `cli.main()` maps usage errors to 1. Test exit codes through `main()`.
- **Windows consoles are cp1252**: keep stderr messages ASCII-safe; stdout content is written as UTF-8 bytes.
- **Windows multiprocessing**: scripts calling the API need `if __name__ == "__main__":`.
- **MuPDF stderr noise** is silenced in `document.py` (`mupdf_display_errors(False)`).

## Possible next steps

- Anthropic Messages API, for opencode Go models served there (Claude, Qwen, MiniMax). Needs per-model handling (some refuse `temperature`).
- Refresh the opencode Go model table from its documentation automatically.
- Office documents (DOCX, PPTX, XLSX) through a PDF export.
- Splitting very dense or very large pages into tiles to cut latency and keep small print legible.

## Versioning

Bump `version` in `pyproject.toml`, run `uv lock`. The version is in the `User-Agent` header.
