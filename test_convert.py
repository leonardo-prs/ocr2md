"""
Real-world usage examples of pdf_to_md.

This file demonstrates how to use the module correctly as a Python library,
not as a CLI tool.
"""

import asyncio
from pathlib import Path

from pdf_to_md import convert_sync, convert


# ─────────────────────────────────────────────────────────────────────────────
# EXAMPLE 1: Convert a PDF synchronously (most common)
# ─────────────────────────────────────────────────────────────────────────────

def example_pdf_sync() -> None:
    """Convert a PDF to Markdown and save it."""
    print("\n=== Example 1: PDF to Markdown (sync) ===\n")

    md = convert_sync(
        "ex.pdf",
        output_path="resultado.md",
    )

    # The result is also returned as a string
    print(f"Converted {len(md)} characters of Markdown")
    print(f"First 300 chars:\n{md[:300]}\n")


# ─────────────────────────────────────────────────────────────────────────────
# EXAMPLE 2: Convert just a few pages
# ─────────────────────────────────────────────────────────────────────────────

def example_pdf_pages() -> None:
    """Convert specific pages only."""
    print("\n=== Example 2: Convert specific pages ===\n")

    md = convert_sync(
        "ex.pdf",
        output_path="resultado_pages.md",
        pages="1-5",  # only pages 1-5
    )

    print(f"Converted pages 1-5: {len(md)} characters")


# ─────────────────────────────────────────────────────────────────────────────
# EXAMPLE 3: Async version (use inside async code)
# ─────────────────────────────────────────────────────────────────────────────

async def example_pdf_async() -> None:
    """Convert asynchronously — useful inside async applications."""
    print("\n=== Example 3: PDF to Markdown (async) ===\n")

    md = await convert(
        "ex.pdf",
        output_path="resultado_async.md",
    )

    print(f"Async conversion: {len(md)} characters")


# ─────────────────────────────────────────────────────────────────────────────
# EXAMPLE 4: OCR a single image
# ─────────────────────────────────────────────────────────────────────────────

def example_image_single() -> None:
    """OCR a single image file."""
    print("\n=== Example 4: Single image OCR ===\n")

    image_path = Path("ex.pdf").with_suffix(".png")
    if not image_path.exists():
        print(f"Skipping (no image at {image_path})")
        return

    md = convert_sync(
        image_path,
        output_path="resultado_image.md",
    )

    print(f"OCR'd single image: {len(md)} characters")


# ─────────────────────────────────────────────────────────────────────────────
# EXAMPLE 5: OCR multiple images concurrently
# ─────────────────────────────────────────────────────────────────────────────

def example_images_batch() -> None:
    """OCR a list of images, process them in parallel, assemble as one doc."""
    print("\n=== Example 5: Batch image OCR ===\n")

    # In a real scenario, you'd have a list of image files from somewhere
    # (filesystem scan, from a database, etc.)
    images = [
        "page1.png",
        "page2.png",
        "page3.png",
    ]

    # Filter to only existing files (for this example)
    images = [p for p in images if Path(p).exists()]
    if not images:
        print("Skipping (no image files found)")
        return

    md = convert_sync(
        images,
        output_path="resultado_batch.md",
        toc=True,  # add a table of contents
    )

    print(f"Batch OCR'd {len(images)} images: {len(md)} characters")


# ─────────────────────────────────────────────────────────────────────────────
# EXAMPLE 6: Custom model and API key
# ─────────────────────────────────────────────────────────────────────────────

def example_custom_credentials() -> None:
    """Override the default model and API key."""
    print("\n=== Example 6: Custom model ===\n")

    # These would come from your config, environment, secrets manager, etc.
    api_key = None  # will fall back to OPENROUTER_API_KEY env var
    model = None    # will fall back to OPENROUTER_MODEL env var

    md = convert_sync(
        "ex.pdf",
        api_key=api_key,
        model=model,
        output_path="resultado_custom.md",
        pages="1-3",
    )

    print(f"Converted with custom config: {len(md)} characters")


# ─────────────────────────────────────────────────────────────────────────────
# EXAMPLE 7: Disable grounding (for scanned PDFs with no text layer)
# ─────────────────────────────────────────────────────────────────────────────

def example_no_grounding() -> None:
    """Disable PDF text layer grounding for scanned documents."""
    print("\n=== Example 7: Scanned PDF (no grounding) ===\n")

    md = convert_sync(
        "ex.pdf",
        output_path="resultado_scanned.md",
        grounding=False,  # skip the text layer
        dpi=200,          # higher DPI for scans
    )

    print(f"Scanned PDF (no grounding): {len(md)} characters")


# ─────────────────────────────────────────────────────────────────────────────
# EXAMPLE 8: Return Markdown without writing to disk
# ─────────────────────────────────────────────────────────────────────────────

def example_string_only() -> None:
    """Get the Markdown as a string without writing a file."""
    print("\n=== Example 8: Return string only ===\n")

    md = convert_sync(
        "ex.pdf",
        output_path=None,  # don't write to disk
        pages="1-2",
    )

    # Now you can do whatever you want with the string:
    # - send it to a database
    # - post it to an API
    # - process it further
    # - display it in your app

    print(f"Got Markdown string ({len(md)} chars) — not written to disk")
    print(f"First 200 chars:\n{md[:200]}\n")


# ─────────────────────────────────────────────────────────────────────────────
# EXAMPLE 9: Resume after interruption
# ─────────────────────────────────────────────────────────────────────────────

def example_resume() -> None:
    """Resume a conversion that was interrupted."""
    print("\n=== Example 9: Resume from .md.partial ===\n")

    # This assumes a previous run was interrupted and created ex.pdf.md.partial
    partial = Path("ex.pdf").with_suffix(".md.partial")
    if not partial.exists():
        print(f"Skipping (no partial file at {partial})")
        return

    md = convert_sync(
        "ex.pdf",
        output_path="resultado_resumed.md",
        resume_path=partial,
    )

    print(f"Resumed conversion: {len(md)} characters")


# ─────────────────────────────────────────────────────────────────────────────
# EXAMPLE 10: Table of Contents
# ─────────────────────────────────────────────────────────────────────────────

def example_toc() -> None:
    """Generate a Table of Contents from headings."""
    print("\n=== Example 10: With Table of Contents ===\n")

    md = convert_sync(
        "ex.pdf",
        output_path="resultado_toc.md",
        toc=True,  # prepend a TOC
        pages="1-5",
    )

    print(f"With TOC: {len(md)} characters")
    # The TOC will be at the top, before all the page content


# ─────────────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    # Run the examples
    print("\n" + "=" * 70)
    print("pdf_to_md: Real-world usage examples")
    print("=" * 70)

    example_pdf_sync()
    example_pdf_pages()
    example_image_single()
    example_images_batch()
    example_custom_credentials()
    example_no_grounding()
    example_string_only()
    example_toc()

    # For async examples, run in an event loop
    print("\n=== Running async example ===\n")
    asyncio.run(example_pdf_async())

    # Resume example (only if there's a partial file)
    example_resume()

    print("\n" + "=" * 70)
    print("All examples completed.")
    print("=" * 70 + "\n")
