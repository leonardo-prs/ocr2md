# pdf_to_md

Convert PDFs and images to Markdown using a vision LLM via [OpenRouter](https://openrouter.ai).

**No local GPU or OCR library required** — the LLM reads each page visually and produces clean, structured Markdown.

---

## What it does

- **PDF → Markdown:** each page is rasterised and sent to the LLM, alongside the PDF text layer as grounding context
- **Images → Markdown:** PNG, JPG, WEBP, GIF, BMP, TIFF all supported
- **Batch processing:** convert thousands of pages with automatic parallel processing and adaptive rate limiting
- **Resume on interrupt:** crash-safe — incomplete conversions can be resumed

---

## Quick example

```python
from pdf_to_md import convert_sync

# Convert a PDF
md = convert_sync("manual.pdf", output_path="manual.md")

# OCR an image
md = convert_sync("scan.png")

# Batch process images
md = convert_sync(["page1.png", "page2.png", "page3.png"])
```

---

## Installation

Requires Python 3.12+.

```bash
pip install pdf-to-md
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

## Key features

### Adaptive concurrency

All items are dispatched at once. If the API rate-limits you (HTTP 429), concurrency automatically reduces by 40%. After 8 seconds of clean operation, it probes upward by 10% to recover headroom. No manual tuning required.

### Crash recovery

Each completed page is written to a `.md.partial` file immediately. If the process crashes, resume with `resume_path=...` and pick up where it left off.

### Grounding context

For PDFs, the text layer is extracted and sent to the LLM alongside the page image. This reduces hallucinations in table values, register names, code identifiers, etc.

### Multiple output formats

- Markdown tables for structured data
- Fenced code blocks with language tags
- LaTeX for mathematical expressions
- `[FIGURE: ...]` placeholders for diagrams
- Preserved footnotes and heading hierarchy

---

## Performance

- **Speed:** pages are processed in parallel; typical document (50 pages) converts in 10–30 seconds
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
- Look at `test_convert.py` for 10 real-world usage patterns
- See [DEVELOPMENT.md](DEVELOPMENT.md) for technical details

---

## Contributing

[Contribution guidelines here]
