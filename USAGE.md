# pdf_to_md — User Guide

Convert PDFs and images to Markdown using a vision LLM. No local setup required — just provide your OpenRouter API key.

Available as both a **CLI tool** (install once, use anywhere) and a **Python library** (import in your code).

---

## Installation

Requires Python 3.12+.

**CLI tool — install globally with uv:**

```bash
uv tool install pdf2md
```

After this, `pdf2md` is available from any directory in your terminal.

**Python library:**

```bash
pip install pdf2md
```

**From source:**

```bash
git clone <repo>
cd pdf2md
uv sync
```

---

## Setup

Set your OpenRouter credentials. The easiest way is a `.env` file in your working directory:

```
OPENROUTER_API_KEY=sk-or-v1-...
OPENROUTER_MODEL=google/gemini-2.5-flash-lite-preview-09-2025
```

Or as environment variables:

```bash
export OPENROUTER_API_KEY=sk-or-v1-...
export OPENROUTER_MODEL=google/gemini-2.5-flash-lite-preview-09-2025
```

You can also pass them directly via `--key` / `--model` (CLI) or `api_key=` / `model=` (Python).

---

## CLI usage

### Quick start

```bash
# Convert a PDF → save to file (JPEG by default)
pdf2md document.pdf -o document.md

# Convert a PDF → print to stdout
pdf2md document.pdf

# OCR an image
pdf2md scan.png -o scan.md

# Batch images (assembled in order)
pdf2md page1.png page2.png page3.png -o document.md
```

### All options

```
Usage: pdf2md [INPUT]... [OPTIONS]

Arguments:
  INPUT   One or more files: a PDF, or any number of images.

Options:
  -o, --output PATH           Write Markdown to this file.
                              Omit to print to stdout.
  --pages TEXT                PDF only: pages to convert.
                              Examples: "1-50", "1,5,10", "all" (default).
  --dpi INTEGER               PDF only: rasterisation DPI. Default: 150.
  --grounding/--no-grounding  PDF only: use text layer as context.
                              Default: off. Requires pymupdf4llm.
  --format TEXT               PDF only: image format. "jpeg" (default) or "png".
  --quality INTEGER           PDF only: JPEG quality 1-100. Default: 85.
  --toc                       Prepend a Table of Contents.
  --model TEXT                Override OPENROUTER_MODEL env var.
  --key TEXT                  Override OPENROUTER_API_KEY env var.
  --prompt PATH               Path to a custom prompt Markdown file.
                              Overrides the default prompt.md.
  --resume PATH               PDF only: resume from an .md.partial file.
  --progress/--no-progress    Show/hide the progress bar. Default: on.
  --help                      Show this message and exit.
```

### CLI examples

**Convert only specific pages:**
```bash
pdf2md manual.pdf -o manual.md --pages 1-50
pdf2md manual.pdf -o manual.md --pages 1,5,10
```

**Higher quality with PNG (lossless, larger payload):**
```bash
pdf2md document.pdf -o doc.md --format png --dpi 200
```

**Adjust JPEG quality:**
```bash
pdf2md document.pdf -o doc.md --quality 95
```

**Enable text-layer grounding (requires pymupdf4llm):**
```bash
pdf2md critical.pdf -o critical.md --grounding
```

**Add a Table of Contents:**
```bash
pdf2md document.pdf -o document.md --toc
```

**Use a different model:**
```bash
pdf2md document.pdf -o doc.md --model qwen/qwen2.5-vl-72b-instruct
```

**Pass API key inline (no .env file):**
```bash
OPENROUTER_API_KEY=sk-or-v1-... pdf2md document.pdf -o doc.md
# or
pdf2md document.pdf -o doc.md --key sk-or-v1-...
```

**Pipe stdout to other tools:**
```bash
pdf2md document.pdf | grep "section"
pdf2md document.pdf | wc -l
pdf2md document.pdf > output.md   # same as -o
```

**Resume after interruption:**
```bash
pdf2md big_document.pdf -o big_document.md --resume big_document.md.partial
```

**Suppress progress bar (useful in scripts):**
```bash
pdf2md document.pdf -o doc.md --no-progress
```

---

## Python library usage

### Quick start

```python
from pdf_to_md import convert_sync

md = convert_sync("document.pdf", output_path="document.md")
```

The Markdown is saved to `document.md` and also returned as a string.

### OCR an image

```python
md = convert_sync("scan.png", output_path="scan.md")
```

Supports PNG, JPG, WEBP, GIF, BMP, TIFF.

### Convert multiple images at once

```python
md = convert_sync(
    ["page1.png", "page2.png", "page3.png"],
    output_path="document.md"
)
```

All images are processed in parallel and assembled into a single Markdown file in the order provided.

---

## Common use cases

### Convert only specific pages

```bash
pdf2md manual.pdf -o manual.md --pages 1-50
```
```python
md = convert_sync("manual.pdf", output_path="manual.md", pages="1-50")
```

Page selection formats: `"all"` (default), `"1-50"`, `"1,5,10"`, `"1-10,20,50-55"`.

### Get Markdown without writing to disk (Python only)

```python
md = convert_sync("document.pdf", output_path=None)
# use `md` however you want — send to DB, API, process further, etc.
```

### Add a Table of Contents

```bash
pdf2md document.pdf -o document.md --toc
```
```python
md = convert_sync("document.pdf", output_path="document.md", toc=True)
```

### Customise the transcription prompt

The default `prompt.md` in the project root controls how the LLM transcribes every page. You can edit it to adjust LaTeX handling, diagram output (Mermaid), image relevance rules, and more.

Use a custom prompt file for a single conversion:

```bash
pdf2md document.pdf -o doc.md --prompt my-prompt.md
```

```python
md = convert_sync("document.pdf", prompt_path="my-prompt.md")
```

The prompt file is plain Markdown. The LLM receives its contents as the user message alongside each page image. You can include `{grounding}` as a placeholder if you want the PDF text layer injected when `grounding=True`.

### Control image format and quality

```bash
# Smallest payload (default)
pdf2md doc.pdf -o doc.md --format jpeg --quality 85

# Highest fidelity
pdf2md doc.pdf -o doc.md --format png --dpi 200
```

```python
# Smallest payload (default)
md = convert_sync("doc.pdf", image_format="jpeg", jpeg_quality=85)

# Highest fidelity
md = convert_sync("doc.pdf", image_format="png", dpi=200)
```

### Enable grounding for critical documents

```bash
pdf2md datasheet.pdf -o datasheet.md --grounding
```

```python
md = convert_sync("datasheet.pdf", grounding=True)
```

> **Note:** grounding requires `pymupdf4llm` to be installed separately:
> ```bash
> pip install pymupdf4llm
> ```

### Use a different model

```bash
pdf2md document.pdf -o doc.md --model qwen/qwen2.5-vl-72b-instruct
```
```python
md = convert_sync("document.pdf", model="qwen/qwen2.5-vl-72b-instruct")
```

### Resume after interruption

If a conversion is interrupted (crash, Ctrl+C, rate limit), resume:

```bash
pdf2md big_document.pdf -o big_document.md --resume big_document.md.partial
```
```python
md = convert_sync(
    "big_document.pdf",
    output_path="big_document.md",
    resume_path="big_document.md.partial",
)
```

A `.md.partial` file is written after each page and deleted on success.

---

## Async usage (Python only)

```python
import asyncio
from pdf_to_md import convert

async def process_documents():
    md = await convert("document.pdf", output_path="document.md")
    return md

result = asyncio.run(process_documents())
```

`convert` and `convert_sync` accept identical parameters.

---

## Output format

The generated Markdown follows standard conventions:

- **Page markers:** `<!-- page N -->` comment before each page (useful for tracking source)
- **Page separation:** pages are divided by `\n\n---\n\n`
- **Headings:** `#`, `##`, `###` hierarchy preserved
- **Tables:** standard Markdown table syntax
- **Code:** fenced code blocks with language tag (`c`, `python`, `bash`, `asm`, etc.)
- **Math:** LaTeX notation — inline `$x=y$` or block `$$x=y$$`
- **Figures:** `[FIGURE: description of diagram]` placeholder
- **Footnotes:** preserved at the bottom of the page
- **Omitted:** page headers, footers, page numbers

---

## Performance

All pages/images are processed in parallel. The system automatically manages concurrency:

- **Dispatch:** all items at once, no artificial limit
- **Rate limiting:** if the API returns HTTP 429 (too many requests), concurrency automatically reduces
- **Recovery:** after 8 seconds of clean operation, concurrency gradually increases back up

You'll see the live concurrency cap (`conc=N`) in the progress bar as it adjusts.

**No manual configuration required.** The throttler finds the optimal concurrency for your API account automatically.

### Reducing payload size

By default, PDF pages are rasterised to **JPEG** (quality 85) which is typically 60–80% smaller than PNG. This means:
- Faster uploads
- Lower latency per request
- Potentially lower costs on some providers

If you need lossless quality for documents with fine detail, use `--format png`.

---

## Choosing a model

Any OpenRouter model with vision support works. Common options:

| Model | Notes |
|---|---|
| `google/gemini-2.5-flash-lite-preview-09-2025` | Default. Best balance of quality and cost. |
| `google/gemini-2.5-flash` | Higher quality, more expensive. |
| `qwen/qwen2.5-vl-72b-instruct` | Top open-source. Best OCR accuracy. |
| `mistralai/pixtral-12b` | Compact Mistral multimodal. |

Check [openrouter.ai/models](https://openrouter.ai/models) for the full list and current pricing.

---

## Troubleshooting

### "No API key provided"

Make sure you've created a `.env` file with `OPENROUTER_API_KEY` or exported it as an environment variable.

```bash
# Check it's set
echo $OPENROUTER_API_KEY
```

### "No model specified"

Set `OPENROUTER_MODEL` in `.env` or pass `model=` explicitly:

```python
md = convert_sync("doc.pdf", model="google/gemini-2.5-flash-lite-preview-09-2025")
```

### "pymupdf4llm not found" when using `--grounding`

Grounding is disabled by default. If you enable it with `--grounding`, you must install the optional dependency:

```bash
pip install pymupdf4llm
```

### Conversion is slow

The module processes all pages in parallel automatically. If it's still slow:

- Check your API rate limits on [openrouter.ai](https://openrouter.ai)
- Watch the `conc=N` indicator in the progress bar — it shows the current parallelism
- If you're hitting rate limits frequently, wait a bit before retrying
- Ensure you're using JPEG (default) rather than PNG for smaller uploads

### Some pages fail

Failed pages are marked with `<!-- CONVERSION_FAILED page N -->` in the output. The run doesn't abort — it continues processing other pages.

Check the progress bar's `failed` counter. Common causes:
- API quota exhausted (402 error)
- Malformed PDF page (unlikely)
- Temporary network issue (retried automatically)

### Out of memory on large PDFs

For PDFs with thousands of pages, memory usage can spike due to parallel processing.

Reduce DPI or convert in chunks:
```python
md1 = convert_sync("huge.pdf", pages="1-1000")
md2 = convert_sync("huge.pdf", pages="1001-2000")
```

---

## API Reference

### `convert_sync(input, **kwargs) → str`

Synchronous conversion. Blocking call.

**Parameters:**
- `input` *(required)* — Path to a PDF, image, or list of image paths
- `api_key` — Override `OPENROUTER_API_KEY` env var
- `model` — Override `OPENROUTER_MODEL` env var
- `output_path` — Where to save the `.md` file (skip if `None`)
- `pages` — PDF only: page selection (default `"all"`)
- `dpi` — PDF only: rasterisation DPI (default `150`)
- `grounding` — PDF only: use text layer as context (default `False`). Requires `pymupdf4llm`.
- `image_format` — PDF only: `"jpeg"` (default) or `"png"`
- `jpeg_quality` — PDF only: JPEG quality 1-100 (default `85`)
- `toc` — Prepend table of contents (default `False`)
- `show_progress` — Show progress bar on stderr (default `True`)
- `resume_path` — PDF only: path to a `.md.partial` file to resume from

**Returns:** Markdown string

**Raises:**
- `FileNotFoundError` — Input file doesn't exist
- `ValueError` — No API key or model could be resolved
- `FatalAPIError` — HTTP 401 (invalid key) or 402 (no credits)

### `convert(input, **kwargs) → Awaitable[str]`

Async version. Use inside `async` functions.

Identical parameters to `convert_sync`.

```python
md = await convert("document.pdf")
```

### `parse_pages(pages_str: str, total: int) → list[int]`

Utility function. Parse a page spec and return a list of 1-based page numbers.

```python
from pdf_to_md import parse_pages

pages = parse_pages("1-5,10,20-25", total=100)
# returns: [1, 2, 3, 4, 5, 10, 20, 21, 22, 23, 24, 25]
```

---

## Cost estimation

Pricing varies by model. For `google/gemini-2.5-flash-lite-preview-09-2025`:

- **Input:** ~$0.10 per million tokens
- **Output:** ~$0.40 per million tokens
- **Images:** ~$0.00025 per image (flat fee)

A typical PDF page generates ~1000 output tokens. So 100 pages costs roughly:

```
(100 pages × 1000 output tokens) / 1M × $0.40 ≈ $0.04
```

Plus the input tokens (varies by page content) and image fees.

Check OpenRouter's pricing calculator at [openrouter.ai/pricing](https://openrouter.ai/pricing).

---

## License

[Your license here]
