from pathlib import Path

from pydantic import BaseModel, Field


class ConversionConfig(BaseModel):
    """Settings of one run, resolved from the user's config and the call arguments."""
    api_key:           str
    model:             str
    base_url:          str                  # e.g. https://opencode.ai/inference/go/openai/v1
    api:               str         = "chat" # "responses" or "chat"
    provider:          str | None  = None   # provider name, for messages
    session_header:    bool        = False  # send x-opencode-session
    prompt_path:       Path | None = None   # custom prompt file override
    concurrency:       int         = 32     # starting number of parallel API calls
    max_concurrency:   int         = 64     # adaptive ceiling; 429s pull the cap back down
    reasoning_effort:  str | None  = "minimal"  # Responses API only
    max_output_tokens: int         = 16384
    session_id:        str | None  = None   # sent as x-opencode-session (stable per run)
    verify:            bool        = True   # check each page and redo suspicious ones


class PageResult(BaseModel):
    page_num:         int    # 1-based
    content:          str
    failed:           bool       = False
    truncated:        bool       = False
    error:            str | None = None  # why it failed, when failed=True
    kind:             str | None = None  # digital, ocr-layer, scanned, blank
    grounded:         bool       = False # the text layer was sent with the image
    issues:           list[str]  = []    # quality warnings left after verification
    attempts:         int        = 0     # API requests made for this page
    seconds:          float      = 0.0
    input_tokens:     int        = 0
    cached_tokens:    int        = 0
    output_tokens:    int        = 0
    reasoning_tokens: int        = 0
    # Text-layer lines in the page margins; only used to drop running heads when
    # assembling, so it is not part of the JSON output.
    margin:           list[str]  = Field(default_factory=list, exclude=True)


class Usage(BaseModel):
    requests:         int = 0
    input_tokens:     int = 0
    cached_tokens:    int = 0
    output_tokens:    int = 0
    reasoning_tokens: int = 0


class ConvertedDocument(BaseModel):
    """Structured result: the full Markdown plus every page on its own."""
    source:       str
    model:        str
    provider:     str | None = None
    markdown:     str
    pages:        list[PageResult]
    failed_pages: list[int]  = []
    seconds:      float      = 0.0
    usage:        Usage      = Usage()
    cost_usd:     float | None = None  # from the model table prices, when known
    error:        str | None = None    # the input could not be opened (nothing converted)
