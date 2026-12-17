"""ocr2md: convert PDFs, scans, images and e-books to Markdown with a vision LLM."""

from .api import (
    convert_document,
    convert_document_sync,
    convert_many,
    convert_many_sync,
    estimate,
    parse_pages,
)
from .models import ConvertedDocument, PageResult, Usage
from .settings import ConfigError

__all__ = [
    "convert_document",
    "convert_document_sync",
    "convert_many",
    "convert_many_sync",
    "estimate",
    "parse_pages",
    "ConfigError",
    "Usage",
    "ConvertedDocument",
    "PageResult",
]
