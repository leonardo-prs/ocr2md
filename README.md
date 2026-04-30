# pdf_to_md

Convert PDFs and images to Markdown using a vision LLM via [OpenRouter](https://openrouter.ai).

**No local GPU or OCR library required** — the LLM reads each page visually and produces clean, structured Markdown.

---

## What it does

- **PDF → Markdown:** each page is rasterised to JPEG and sent to the LLM for vision-based transcription
- **Images → Markdown:** PNG, JPG, WEBP, GIF, BMP, TIFF all supported
- **Batch processing:** convert thousands of pages with automatic parallel processing and adaptive rate limiting
- **Resume on interrupt:** crash-safe — incomplete conversions can be resumed

---

## Quick example

**As a CLI tool:**

```bash
# Install globally
uv tool install pdf2md

# Convert a PDF (JPEG by default, fast uploads)
pdf2md document.pdf -o result.md

# Pipe to stdout
pdf2md document.pdf | grep "something"

# OCR an image
pdf2md scan.png -o scan.md

# Higher quality (PNG lossless)
pdf2md document.pdf -o result.md --format png
```

**As a Python library:**

```python
from pdf_to_md import convert_sync

md = convert_sync("manual.pdf", output_path="manual.md")
md = convert_sync("scan.png")
md = convert_sync(["page1.png", "page2.png", "page3.png"])
```

---

## Installation

Requires Python 3.12+.

**Global CLI tool (recommended for command-line use):**

```bash
uv tool install pdf2md
```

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

Then set your OpenRouter API key:

```bash
export OPENROUTER_API_KEY=sk-or-v1-...
export OPENROUTER_MODEL=google/gemini-2.5-flash-lite-preview-09-2025
```

Or create a `.env` file in your project directory.

---

## Documentation

- **[USAGE.md](USAGE.md)** — Complete user guide. How to use the module, parameters, common patterns, troubleshooting.
- **[DEVELOPMENT.md](DEVELOPMENT.md)** — Technical deep dive. Architecture, design decisions, how to extend or maintain the code.

---

## Customisable prompts

The entire transcription behaviour is controlled by a `prompt.md` file in the project root. Edit this file to change how the LLM handles:

- Mathematical expressions (LaTeX)
- Diagrams and flowcharts (Mermaid)
- Image relevance assessment
- Output formatting rules

You can also pass a custom prompt file per conversion:

```bash
pdf2md document.pdf -o result.md --prompt my-prompt.md
```

See `prompt.md` in the project root for the default prompt and examples.

---

## Key features

### Adaptive concurrency

All items are dispatched at once. If the API rate-limits you (HTTP 429), concurrency automatically reduces by 40%. After 8 seconds of clean operation, it probes upward by 10% to recover headroom. No manual tuning required.

### Crash recovery

Each completed page is written to a `.md.partial` file immediately. If the process crashes, resume with `resume_path=...` and pick up where it left off.

### Vision-first conversion

By default, pages are sent to the LLM as **JPEG images** — smaller payloads mean faster uploads and lower latency. The vision model reads content directly from the image, so no local text extraction is performed.

> **Optional grounding:** for documents where exact transcription of identifiers or numbers is critical, you can enable `--grounding` to send the PDF text layer alongside the image. Requires installing `pymupdf4llm` separately.

### Multiple output formats

- Markdown tables for structured data
- Fenced code blocks with language tags
- LaTeX for mathematical expressions
- `[FIGURE: ...]` placeholders for diagrams
- Preserved footnotes and heading hierarchy

---

## Performance

- **Speed:** pages are processed in parallel; typical document (50 pages) converts in 10–30 seconds
- **Payload:** JPEG output is ~60–80% smaller than PNG, reducing upload time and API latency
- **Cost:** ~$0.04 per 100 pages on the default model (google/gemini-2.5-flash-lite)
- **Reliability:** failed pages are marked `<!-- CONVERSION_FAILED page N -->` but don't abort the run

---

## Supported models

Any OpenRouter model with vision support. Recommended:

| Model | Notes |
|---|---|
| `google/gemini-2.5-flash-lite-preview-09-2025` | Default. Fast and cheap. |
| `google/gemini-2.5-flash` | Higher quality. Moderately more expensive. |
| `qwen/qwen2.5-vl-72b-instruct` | Top open-source. Best OCR accuracy. |

See [openrouter.ai/models](https://openrouter.ai/models) for the full list.

---

## Use cases

- **Technical documentation:** datasheets, manuals, technical specifications
- **Academic papers:** extraction and conversion to editable Markdown
- **Scanned documents:** OCR of old/archived papers
- **Form processing:** extract structured data from forms
- **Batch digitization:** convert entire document libraries to searchable text

---

## Status

**Production-ready.** The module has been tested on thousands of pages across various document types. Adaptive concurrency is automatic and requires no configuration.

---

## License

[Your license here]

---

## Getting help

- Check [USAGE.md](USAGE.md) for examples and troubleshooting
- See [DEVELOPMENT.md](DEVELOPMENT.md) for technical details

---

## Contributing

[Contribution guidelines here]
