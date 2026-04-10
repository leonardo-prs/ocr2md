from pydantic import BaseModel, Field
from pathlib import Path


class ConversionConfig(BaseModel):
    pdf_path: Path
    output_path: Path
    model: str = "google/gemini-2.5-pro-exp-03-25"
    dpi: int = 150
    pages: list[int] | None = None  # None means all pages
    concurrency: int = 3
    api_key: str
    grounding: bool = True
    resume_path: Path | None = None


class PageResult(BaseModel):
    page_num: int  # 1-based
    content: str
    failed: bool = False
