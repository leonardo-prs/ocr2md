"""pdf2md — CLI entry point.

Thin wrapper around convert_sync(). All conversion logic lives in api.py.

Usage examples:
    pdf2md document.pdf                        # → stdout
    pdf2md document.pdf -o result.md           # → file
    pdf2md scan.png -o scan.md                 # image OCR
    pdf2md p1.png p2.png p3.png -o doc.md      # batch images
    pdf2md document.pdf --pages 1-50
    pdf2md document.pdf --no-grounding --dpi 200
    OPENROUTER_API_KEY=sk-... pdf2md doc.pdf
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated, Optional

import typer

from .api import _IMAGE_EXTS, convert_sync
from .converter import FatalAPIError

app = typer.Typer(
    name="pdf2md",
    help="Convert PDFs and images to Markdown using a vision LLM.",
    add_completion=False,
    no_args_is_help=True,
)


def _default_output(inputs: list[Path]) -> Optional[Path]:
    """When -o is omitted, return None (stdout).  Called only for informational use."""
    return None


@app.command()
def main(
    input: Annotated[
        list[Path],
        typer.Argument(
            help="One or more input files. Pass a PDF or any number of images "
                 "(PNG, JPG, WEBP, GIF, BMP, TIFF).",
            show_default=False,
        ),
    ],
    output: Annotated[
        Optional[Path],
        typer.Option(
            "-o", "--output",
            help="Write Markdown to this file. Omit to print to stdout.",
            show_default=False,
        ),
    ] = None,
    pages: Annotated[
        str,
        typer.Option(
            help='PDF only: pages to convert. Examples: "all", "1-50", "1,5,10".',
        ),
    ] = "all",
    dpi: Annotated[
        int,
        typer.Option(
            help="PDF only: rasterisation DPI. Higher = better quality, bigger payload.",
        ),
    ] = 150,
    grounding: Annotated[
        bool,
        typer.Option(
            "--grounding/--no-grounding",
            help="PDF only: use the text layer as context to reduce hallucinations. "
                 "Requires pymupdf4llm. Default is off for faster vision-only conversion.",
        ),
    ] = False,
    toc: Annotated[
        bool,
        typer.Option(
            "--toc",
            help="Prepend a Table of Contents built from headings.",
        ),
    ] = False,
    model: Annotated[
        Optional[str],
        typer.Option(
            "--model",
            help="Model ID. Overrides the OPENROUTER_MODEL / MODEL env var.",
            show_default=False,
        ),
    ] = None,
    key: Annotated[
        Optional[str],
        typer.Option(
            "--key",
            help="API key. Overrides the OPENROUTER_API_KEY / API_KEY env var.",
            show_default=False,
        ),
    ] = None,
    base_url: Annotated[
        Optional[str],
        typer.Option(
            "--base-url",
            help="Custom LLM API base URL. Overrides the provider default and API_BASE_URL env var.",
            show_default=False,
        ),
    ] = None,
    provider: Annotated[
        Optional[str],
        typer.Option(
            "--provider",
            help="Provider preset: openrouter, opencode-go, opencode-zen. "
                 "When set, credentials are read from prefixed env vars (e.g. OPENCODE_GO_API_KEY). "
                 "Overrides the generic API_KEY / API_BASE_URL vars.",
            show_default=False,
        ),
    ] = None,
    image_format: Annotated[
        str,
        typer.Option(
            "--format",
            help='PDF only: image format sent to the LLM. "jpeg" (default, smaller) or "png" (lossless).',
        ),
    ] = "jpeg",
    jpeg_quality: Annotated[
        int,
        typer.Option(
            "--quality",
            help="PDF only: JPEG quality (1-100) when format is jpeg. Default: 85.",
        ),
    ] = 85,
    prompt: Annotated[
        Optional[Path],
        typer.Option(
            "--prompt",
            help="Path to a custom prompt Markdown file. Overrides the default prompt.md.",
            show_default=False,
        ),
    ] = None,
    resume: Annotated[
        Optional[Path],
        typer.Option(
            "--resume",
            help="PDF only: path to an existing .md.partial file to resume from.",
            show_default=False,
        ),
    ] = None,
    progress: Annotated[
        bool,
        typer.Option(
            "--progress/--no-progress",
            help="Show/hide the progress bar on stderr.",
        ),
    ] = True,
    env: Annotated[
        Optional[Path],
        typer.Option(
            "-e", "--env",
            help="Path to a .env file with credentials. Overrides any .env in the current directory.",
            show_default=False,
        ),
    ] = None,
) -> None:
    # ── Validate inputs ───────────────────────────────────────────────────────
    for p in input:
        if not p.exists():
            typer.echo(f"Error: file not found: {p}", err=True)
            raise typer.Exit(code=1)

    suffixes = {p.suffix.lower() for p in input}
    has_pdf = ".pdf" in suffixes
    has_images = suffixes - {".pdf"}
    unsupported = has_images - _IMAGE_EXTS

    if unsupported:
        typer.echo(f"Error: unsupported file type(s): {', '.join(unsupported)}", err=True)
        raise typer.Exit(code=1)

    if has_pdf and len(input) > 1:
        typer.echo("Error: pass only one PDF at a time. For multiple files, use images.", err=True)
        raise typer.Exit(code=1)

    # When writing to stdout, suppress progress unless stderr is a TTY
    # (avoids garbled output when stdout is piped)
    show_progress = progress and (output is not None or sys.stderr.isatty())

    # ── Determine actual input (single item vs. list) ─────────────────────────
    if len(input) == 1:
        src = input[0]
    else:
        src = input  # list[Path] → batch image mode

    # ── Run conversion ────────────────────────────────────────────────────────
    try:
        md = convert_sync(
            src,
            api_key=key,
            model=model,
            base_url=base_url,
            provider=provider,
            output_path=output,
            pages=pages,
            dpi=dpi,
            grounding=grounding,
            image_format=image_format,
            jpeg_quality=jpeg_quality,
            prompt_path=prompt,
            toc=toc,
            show_progress=show_progress,
            resume_path=resume,
            env_file=env,
        )
    except FileNotFoundError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(code=1)
    except ValueError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(code=1)
    except FatalAPIError as e:
        typer.echo(f"API error: {e}", err=True)
        raise typer.Exit(code=1)

    # ── Output ────────────────────────────────────────────────────────────────
    if output is None:
        # Print to stdout — progress was already suppressed or went to stderr
        typer.echo(md, nl=False)
