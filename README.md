# ocr2md

Convert PDFs, scans, images and e-books to clean Markdown with a cloud vision LLM. Rendering runs locally and is light; transcription runs at the provider, many pages at a time, so there is no local GPU or OCR engine to install. Built for large volumes with cheap frontier models: the default, `muse-spark-1.3-contributor` on [opencode Go](https://opencode.ai), costs about **US$ 0.0006 per page**.

```bash
ocr2md setup                    # once: provider, model, API key
ocr2md report.pdf -o report.md  # convert
```

## Why it is accurate

Sending a page image to a model is the easy part. ocr2md also:

- **Uses what the PDF already contains.** On born-digital pages the embedded text layer goes with the image, so names, numbers and identifiers come out exact. Running headers, footers and page numbers are detected across pages and left out; accessibility tags (spoken math such as "upper U equals StartFraction…") are ignored; PDF bookmarks set heading levels; external links become Markdown links.
- **Renders at the resolution the model reads** (a pixel budget, 3.1 MP by default), with page rotation applied.
- **Checks every page** for skipped text (against the text layer), repetition loops and truncation, redoes a failing page once and keeps the better attempt. What still fails is reported per page.
- **Joins pages back together**: paragraphs and hyphenated words cut by a page break (also across floated figures and footnotes), and tables continued on the next page.
- **Skips blank pages** without a request.

Tables come out as Markdown tables, math as LaTeX, and figures as a Mermaid diagram or a detailed `[DIAGRAM: …]` description.

Measured on 25 real pages (book pages with math, datasheet tables and diagrams, two-column papers, references, image-only copies), word by word against the PDF text: recall ≈ 0.99, precision ≈ 0.99, numbers 0.94–1.00. 30 pages convert in about 12 s, 150 in about 50 s.

## Install

```bash
uv tool install ocr2md      # or: pipx install ocr2md
```

From a checkout: `uv tool install .`. Requires Python 3.12+ (uv installs it if needed). Windows, macOS and Linux.

## Set up

```bash
ocr2md setup
```

asks for the provider (default `opencode-go`), the model and the API key, stores the key in the operating system's credential store (Windows Credential Manager, macOS Keychain, Linux Secret Service), and sends one small test image.

Non-interactive (scripts, CI, agents):

```bash
printf '%s' "$KEY" | ocr2md auth set opencode-go --stdin
# or just export the variable: OPENCODE_GO_API_KEY=...
ocr2md doctor          # checks config, key, provider; --live sends one test image
```

## Use

```bash
ocr2md paper.pdf                         # Markdown to stdout
ocr2md paper.pdf -o paper.md             # to a file
ocr2md paper.pdf -p 1-20 -o intro.md     # pages: 1-50, 1,5,10, 10-
ocr2md scans/ -d markdown/               # a folder: one .md per file (-r for subfolders)
ocr2md p1.jpg p2.jpg p3.jpg --merge -o letter.md   # several images, one document
ocr2md book.epub -o book.md              # XPS, EPUB, MOBI, FB2, CBZ, SVG, TIFF too
ocr2md library/ -r --dry-run             # pages, page kinds, expected tokens and cost; no API calls
```

- Re-running a folder conversion skips files whose output is newer than the input (`--overwrite` redoes them).
- An interrupted run resumes where it stopped: run the same command again (`--fresh` starts over).
- `-f json` writes the document as JSON: the Markdown plus every page with its kind (digital, scanned, blank…), issues and token usage.
- `ocr2md convert --help` lists every option.

Supported inputs: PDF, XPS, EPUB, MOBI, FB2, CBZ, SVG and multi-page TIFF; images in PNG, JPG, WEBP, GIF, BMP, TIFF, PNM and JPEG 2000.

## For AI agents and scripts

`ocr2md guide` prints a short guide written for agents. The essentials:

```bash
ocr2md report.pdf -o report.md --json -q
```

prints only a summary on stdout, so a long document does not flood the agent's context:

```json
{"ok": true, "files": [{"input": "report.pdf", "output": "report.md", "status": "converted",
  "pages": 12, "failed_pages": [], "pages_with_issues": [], "seconds": 9.4, "cost_usd": 0.0071,
  "usage": {"requests": 12, "input_tokens": 81234, "cached_tokens": 25300, "output_tokens": 7400, "reasoning_tokens": 300}}]}
```

| Exit code | Meaning |
|---|---|
| 0 | Everything converted. |
| 1 | Bad input or usage. |
| 2 | Output written, some pages failed: run the same command again. |
| 3 | Setup problem: no key, invalid key, no credits, unknown model. `ocr2md doctor` says which. |

No prompts when stdin is not a terminal, no progress bar when stderr is not a terminal, and `--json` on `doctor`, `models`, `auth status`, `config show` and `--dry-run` too.

Python:

```python
from ocr2md import convert_document_sync

if __name__ == "__main__":     # required on Windows: pages render in worker processes
    doc = convert_document_sync("report.pdf", pages="1-10", show_progress=False)
    print(doc.markdown, doc.failed_pages, doc.cost_usd)
```

`convert_many_sync([...])` converts several inputs through one connection pool, and `estimate([...])` is the dry run.

## Configuration

Settings live in one TOML file, `~/.config/ocr2md/config.toml` on Windows, macOS and Linux alike (`$XDG_CONFIG_HOME` is honoured; `OCR2MD_CONFIG` overrides; `ocr2md config path` prints it). Nothing is read from the current directory.

```bash
ocr2md config show                                        # effective settings, key masked
ocr2md config set providers.opencode-go.model gpt-6-luna  # default model of a provider
ocr2md config set provider openrouter                     # default provider
ocr2md models                                             # models: API, image support, cost per page
```

API keys are looked up in this order: the provider's environment variable (`OPENCODE_GO_API_KEY`, `OPENROUTER_API_KEY`, …), `OCR2MD_API_KEY`, the OS credential store (`ocr2md auth set`), and last `api_key` in the config file. There is no command-line flag for keys, so they never end up in shell history.

Any OpenAI-compatible endpoint can be added as a provider:

```toml
# config.toml
provider = "local"

[providers.local]
base_url = "http://localhost:8000/v1"   # /chat/completions or /responses is appended
model = "qwen2.5-vl-7b"
api = "chat"                            # default API for this provider's models
api_key_env = "LOCAL_API_KEY"

[providers.local.models]
"my-responses-model" = "responses"      # per-model API override
```

Keys are only sent over HTTPS (plain HTTP is allowed for localhost, or with `allow_http = true`). Built-in providers: `opencode-go` (default, with its model table) and `openrouter`.

Environment variables `OCR2MD_PROVIDER` and `OCR2MD_MODEL` override the config for one shell.

## Privacy

Pages are sent to the provider you configure. `muse-spark-*-contributor` models are discounted in exchange for the provider training on prompts and completions (no zero data retention); `ocr2md models` marks such models. Do not send confidential documents to them. See [SECURITY.md](SECURITY.md).

## Limitations

- Only models that accept images work; `ocr2md models` shows what is known, `ocr2md doctor --live -m MODEL` tests one.
- Word, PowerPoint and spreadsheets are not read directly; export them to PDF first.
- Very large pages (posters, A3 drawings) are downscaled to the pixel budget; raise `--max-pixels` if the model allows it.

## Development

See [DEVELOPMENT.md](DEVELOPMENT.md) for the architecture, design decisions, tests and the accuracy benchmark.
