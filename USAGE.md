# pdf_to_md — User Guide

Convert PDFs and images to Markdown using a vision LLM. No local setup required — just provide your OpenRouter API key.

---

## Installation

Requires Python 3.12+.

```bash
pip install pdf-to-md
```

Or clone and install locally:

```bash
git clone <repo>
cd pdf2md
pip install -e .
```

---

## Setup

Create a `.env` file in your project root or home directory:

```
OPENROUTER_API_KEY=sk-or-v1-...
OPENROUTER_MODEL=google/gemini-2.5-flash-lite-preview-09-2025
```

Or export them as environment variables:

```bash
export OPENROUTER_API_KEY=sk-or-v1-...
export OPENROUTER_MODEL=google/gemini-2.5-flash-lite-preview-09-2025
```

The module loads `.env` automatically on first import.

---

## Quick start

### Convert a PDF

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

```python
md = convert_sync(
    "manual.pdf",
    output_path="manual.md",
    pages="1-50",  # pages 1 through 50
)
```

Page selection formats:
- `"all"` — every page (default)
- `"1-50"` — pages 1 through 50
- `"1,5,10"` — only pages 1, 5, and 10
- `"1-10,20,50-55"` — combination of ranges and individual pages

### Get Markdown without writing to disk

```python
md = convert_sync("document.pdf", output_path=None)

# Now use `md` as a string: send it to an API, database, etc.
print(md)
```

### Add a Table of Contents

```python
md = convert_sync(
    "document.pdf",
    output_path="document.md",
    toc=True,  # prepend a TOC built from headings
)
```

### Higher quality for scanned documents

```python
md = convert_sync(
    "scan.pdf",
    output_path="scan.md",
    dpi=200,        # higher resolution (default 150)
    grounding=False,  # scanned docs have no text layer
)
```

### Use a different model

```python
md = convert_sync(
    "document.pdf",
    model="qwen/qwen2.5-vl-72b-instruct",  # override default model
)
```

### Pass API key directly

```python
md = convert_sync(
    "document.pdf",
    api_key="sk-or-v1-your-key-here",  # override env var
)
```

### Resume after interruption

If a conversion is interrupted (crash, Ctrl+C, rate limit), resume from where it stopped:

```python
md = convert_sync(
    "big_document.pdf",
    output_path="big_document.md",
    resume_path="big_document.md.partial",  # existing partial file
)
```

A `.md.partial` file is created after each page and deleted on success.

---

## Async usage

For use inside async applications:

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

### Conversion is slow

The module processes all pages in parallel automatically. If it's still slow:

- Check your API rate limits on [openrouter.ai](https://openrouter.ai)
- Watch the `conc=N` indicator in the progress bar — it shows the current parallelism
- If you're hitting rate limits frequently, wait a bit before retrying

### Some pages fail

Failed pages are marked with `<!-- CONVERSION_FAILED page N -->` in the output. The run doesn't abort — it continues processing other pages.

Check the progress bar's `failed` counter. Common causes:
- API quota exhausted (402 error)
- Malformed PDF page (unlikely)
- Temporary network issue (retried automatically)

### Out of memory on large PDFs

For PDFs with thousands of pages, memory usage can spike due to parallel processing.

Reduce DPI:
```python
md = convert_sync("huge.pdf", dpi=100)  # default 150
```

Or convert in chunks:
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
- `grounding` — PDF only: use text layer as context (default `True`)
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

## Examples

See `test_convert.py` in the repository for 10 real-world usage examples.

```bash
python test_convert.py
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
