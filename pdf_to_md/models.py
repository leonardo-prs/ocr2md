from pydantic import BaseModel
from pathlib import Path


class ConversionConfig(BaseModel):
    pdf_path:      Path | None  = None   # None for image OCR mode
    output_path:   Path         = Path(".")
    model:         str          = "google/gemini-2.5-flash-lite-preview-09-2025"
    dpi:           int          = 150
    pages:         list[int] | None = None   # None = all pages
    api_key:       str
    grounding:     bool         = False  # disabled by default — vision-only is faster
    ocr_mode:      bool         = False  # True → generic OCR prompts
    image_format:  str          = "jpeg"   # "png" or "jpeg"
    jpeg_quality:  int          = 85
    prompt_path:   Path | None  = None   # custom prompt.md override
    base_url:      str | None   = None   # LLM API base URL (e.g. OpenRouter or Opencode Go)
    provider:      str | None   = None   # Provider name (e.g. openrouter, opencode-go, opencode-zen)


class PageResult(BaseModel):
    page_num: int    # 1-based
    content:  str
    failed:   bool  = False
