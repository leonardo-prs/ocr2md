"""Low-level page conversion: one image → Markdown via a vision LLM.

Two wire formats are spoken:

- Responses: muse-spark on opencode Go, the model ocr2md is tuned for.
- Chat Completions: the free opencode Go vision models used for testing, and any
  OpenAI-compatible endpoint.

The system prompt (the static transcription rules) is identical for every page,
so providers that cache prompt prefixes reuse it across the whole document.
Everything that changes per page (text layer, outline hints) goes in the user turn.
"""

import asyncio
import base64
import logging
import time
from dataclasses import dataclass, field
from importlib import metadata, resources
from pathlib import Path

import httpx

from .catalog import RESPONSES
from .models import ConversionConfig, PageResult
from .throttle import ERROR, OK, RATE_LIMITED, TIMEOUT, AdaptiveThrottler

logger = logging.getLogger(__name__)


# Backoff (seconds) between attempts on transient errors. 429s also feed the
# throttler, and a Retry-After header from the provider overrides the delay.
_RETRY_DELAYS = [2, 4, 8, 16, 30]
_MAX_RETRY_AFTER = 60

_USER_MESSAGE = (
    "Transcribe the page image into Markdown, following the system instructions exactly."
)
_GROUNDING_NOTE = (
    "Below is the text layer embedded in this PDF page, extracted automatically. "
    "Its characters are exact (names, numbers, symbols), but its order, spacing and "
    "line breaks are not reliable, and it carries no formatting. Take structure, "
    "reading order, tables and math from the image; take spelling and digits from "
    "the text layer whenever the image is ambiguous. Never copy a line that is not "
    "visible on the page, and still omit running headers, footers and page numbers "
    "even though the text layer may contain them."
)


def _version() -> str:
    try:
        return metadata.version("ocr2md")
    except metadata.PackageNotFoundError:
        return "dev"


_USER_AGENT = f"ocr2md/{_version()}"


class FatalAPIError(Exception):
    """Non-retryable API error (bad key, no credits, unknown model). Aborts the run."""


class PageAPIError(Exception):
    """HTTP 400 for one page (content filter, oversized image…). Fails only that page."""


class RateLimitError(Exception):
    """HTTP 429 — caller should notify the throttler."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class EmptyResponseError(Exception):
    """The model returned no text. Usually transient, so it is retried."""


@dataclass
class Usage:
    input_tokens:     int = 0
    cached_tokens:    int = 0
    output_tokens:    int = 0
    reasoning_tokens: int = 0

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.cached_tokens += other.cached_tokens
        self.output_tokens += other.output_tokens
        self.reasoning_tokens += other.reasoning_tokens


@dataclass
class Reply:
    text:      str
    truncated: bool
    usage:     Usage = field(default_factory=Usage)


@dataclass(frozen=True)
class Endpoint:
    """Everything about the target API that is the same for every page of a run."""
    url:      str
    headers:  dict[str, str]
    protocol: str
    provider: str
    label:    str

    @property
    def responses_api(self) -> bool:
        return self.protocol == RESPONSES


@dataclass
class RunState:
    """Shared across the pages of one run."""
    any_success: bool = False


def load_prompt(prompt_path: str | Path | None = None) -> str:
    """Return the system prompt: ``prompt_path`` if given, else the bundled one."""
    if prompt_path is not None:
        path = Path(prompt_path)
        if not path.exists():
            raise FileNotFoundError(f"Prompt file not found: {path}")
        return path.read_text(encoding="utf-8").strip()
    bundled = resources.files("ocr2md").joinpath("prompt.md")
    return bundled.read_text(encoding="utf-8").strip()


def _family(url: str) -> str:
    """Provider family from the API URL (decides a few provider-specific fields)."""
    lowered = url.lower()
    if "openrouter.ai" in lowered:
        return "openrouter"
    if "opencode.ai" in lowered:
        return "opencode"
    return "generic"


def endpoint_url(config: ConversionConfig) -> str:
    """``base_url`` plus the path of the API the model is served on."""
    suffix = "/responses" if config.api == RESPONSES else "/chat/completions"
    return config.base_url.rstrip("/") + suffix


def make_endpoint(config: ConversionConfig) -> Endpoint:
    url = endpoint_url(config)
    family = _family(url)
    headers = {
        "Authorization": f"Bearer {config.api_key}",
        "Content-Type": "application/json",
        "User-Agent": _USER_AGENT,
    }
    if family == "openrouter":
        headers["HTTP-Referer"] = "ocr2md"
        headers["X-Title"] = "ocr2md"
    if config.session_header and config.session_id:
        # opencode Go rejects requests without it, and routes a session to the
        # same backend, which is what keeps the system prompt in its cache.
        headers["x-opencode-session"] = config.session_id
    return Endpoint(
        url=url,
        headers=headers,
        protocol=config.api,
        provider=family,
        label=config.provider or family,
    )


def make_client(max_connections: int) -> httpx.AsyncClient:
    """One pooled client per run: keep-alive connections, no TLS handshake per page."""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(240.0, connect=15.0),
        limits=httpx.Limits(
            max_connections=max_connections,
            max_keepalive_connections=max_connections,
        ),
    )


def _build_payload(
    config: ConversionConfig,
    endpoint: Endpoint,
    system_text: str,
    user_text: str,
    image_bytes: bytes,
    mime_type: str,
) -> dict:
    data_url = f"data:{mime_type};base64,{base64.b64encode(image_bytes).decode()}"

    if endpoint.protocol == RESPONSES:
        body: dict = {
            "model": config.model,
            "instructions": system_text,
            "input": [{
                "role": "user",
                "content": [
                    {"type": "input_image", "image_url": data_url},
                    {"type": "input_text", "text": user_text},
                ],
            }],
            "temperature": 0,
            "max_output_tokens": config.max_output_tokens,
            "store": False,
        }
        if endpoint.provider == "opencode" and config.reasoning_effort:
            body["reasoning"] = {"effort": config.reasoning_effort}
        return body

    return {
        "model": config.model,
        "messages": [
            {"role": "system", "content": system_text},
            {"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": data_url}},
                {"type": "text", "text": user_text},
            ]},
        ],
        "temperature": 0,
        "max_tokens": config.max_output_tokens,
    }


def _int(value) -> int:
    return value if isinstance(value, int) else 0


def _parse_usage(data: dict, protocol: str) -> Usage:
    u = data.get("usage") or {}
    if protocol == RESPONSES:
        return Usage(
            input_tokens=_int(u.get("input_tokens")),
            cached_tokens=_int((u.get("input_tokens_details") or {}).get("cached_tokens")),
            output_tokens=_int(u.get("output_tokens")),
            reasoning_tokens=_int((u.get("output_tokens_details") or {}).get("reasoning_tokens")),
        )
    return Usage(
        input_tokens=_int(u.get("prompt_tokens")),
        cached_tokens=_int((u.get("prompt_tokens_details") or {}).get("cached_tokens")),
        output_tokens=_int(u.get("completion_tokens")),
        reasoning_tokens=_int((u.get("completion_tokens_details") or {}).get("reasoning_tokens")),
    )


def _parse_response(data: dict, endpoint: Endpoint) -> Reply:
    """Text, truncation flag and token usage from any of the wire formats."""
    usage = _parse_usage(data, endpoint.protocol)

    if endpoint.protocol == RESPONSES:
        if data.get("status") == "failed":
            raise EmptyResponseError(f"Response failed: {data.get('error')}")
        parts = [
            part.get("text", "")
            for item in data.get("output", [])
            if item.get("type") == "message"
            for part in item.get("content", [])
            if part.get("type") == "output_text"
        ]
        return Reply("".join(parts).strip(), data.get("status") == "incomplete", usage)

    choices = data.get("choices") or []
    if not choices:
        raise EmptyResponseError("Empty choices in LLM response.")
    choice = choices[0]
    content = choice.get("message", {}).get("content") or ""
    if isinstance(content, list):  # some providers return typed content parts
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return Reply(content.strip(), choice.get("finish_reason") == "length", usage)


def _error_detail(response: httpx.Response) -> str:
    try:
        err = response.json().get("error", {})
        if isinstance(err, dict):
            return str(err.get("message") or err)[:300]
        return str(err)[:300]
    except Exception:
        return response.text[:300]


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, (RateLimitError, EmptyResponseError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (408, 409, 500, 502, 503, 504, 529)
    if isinstance(exc, httpx.TransportError):  # timeouts, resets, protocol errors
        return True
    return False


def build_user_text(grounding_text: str = "", context: str = "") -> str:
    """The per-page user turn: instruction, optional document context, optional text layer."""
    text = _USER_MESSAGE
    if context:
        text += f"\n\n<document_context>\n{context}\n</document_context>"
    if grounding_text:
        text += f"\n\n{_GROUNDING_NOTE}\n\n<text_layer>\n{grounding_text}\n</text_layer>"
    return text


async def request_markdown(
    image_bytes: bytes,
    user_text: str,
    config: ConversionConfig,
    *,
    client: httpx.AsyncClient,
    endpoint: Endpoint,
    system_prompt: str,
    mime_type: str = "image/png",
    throttler: AdaptiveThrottler | None = None,
    state: RunState | None = None,
) -> tuple[Reply, int]:
    """One page request with retries. Returns the reply and the number of attempts.

    Raises FatalAPIError for account/model problems, PageAPIError for a 400 that
    only concerns this page, or the last transient error when retries run out.
    """
    payload = _build_payload(config, endpoint, system_prompt, user_text, image_bytes, mime_type)
    last_exc: Exception | None = None

    for attempt, delay in enumerate(_RETRY_DELAYS, start=1):
        started = time.monotonic()
        try:
            reply = await _call_api(payload, config, client, endpoint, state)
        except (FatalAPIError, PageAPIError):
            raise
        except Exception as exc:
            if not _is_retryable(exc):
                raise
            last_exc = exc
            if throttler is not None and not isinstance(exc, EmptyResponseError):
                throttler.record(_outcome_of(exc))
            wait = float(delay)
            if isinstance(exc, RateLimitError) and exc.retry_after:
                wait = min(max(wait, exc.retry_after), _MAX_RETRY_AFTER)
            if attempt < len(_RETRY_DELAYS):
                logger.info(
                    "Retryable error (attempt %d/%d), retrying in %.0fs: %s",
                    attempt, len(_RETRY_DELAYS), wait, exc,
                )
                await asyncio.sleep(wait)
        else:
            if throttler is not None:
                throttler.record(OK, time.monotonic() - started)
            if state is not None:
                state.any_success = True
            return reply, attempt

    raise last_exc  # type: ignore[misc]


async def convert_page(
    image_bytes: bytes,
    grounding_text: str,
    config: ConversionConfig,
    page_num: int,
    *,
    client: httpx.AsyncClient,
    endpoint: Endpoint,
    system_prompt: str,
    mime_type: str = "image/png",
    throttler: AdaptiveThrottler | None = None,
    context: str = "",
    state: RunState | None = None,
) -> PageResult:
    """Convert a single pre-rendered page image to Markdown (one request, no validation).

    Failures other than fatal API errors are returned as a ``failed`` PageResult,
    so one bad page does not stop the rest of the document.
    """
    started = time.monotonic()
    try:
        reply, attempts = await request_markdown(
            image_bytes, build_user_text(grounding_text, context), config,
            client=client, endpoint=endpoint, system_prompt=system_prompt,
            mime_type=mime_type, throttler=throttler, state=state,
        )
    except FatalAPIError:
        raise
    except Exception as exc:
        logger.warning("Page %d failed: %s", page_num, exc)
        return failed_result(page_num, str(exc) or type(exc).__name__)

    content = reply.text
    if reply.truncated:
        logger.warning("Page %d hit the output limit; transcription may be incomplete.", page_num)
        content += "\n\n<!-- TRUNCATED: model output limit reached -->"
    return PageResult(
        page_num=page_num, content=content, truncated=reply.truncated,
        attempts=attempts, seconds=round(time.monotonic() - started, 2),
        **usage_fields(reply.usage),
    )


def failed_result(page_num: int, error: str) -> PageResult:
    return PageResult(
        page_num=page_num,
        content=f"<!-- CONVERSION_FAILED page {page_num} -->",
        failed=True,
        error=error,
    )


def usage_fields(usage: Usage) -> dict:
    return {
        "input_tokens": usage.input_tokens,
        "cached_tokens": usage.cached_tokens,
        "output_tokens": usage.output_tokens,
        "reasoning_tokens": usage.reasoning_tokens,
    }


def _outcome_of(exc: BaseException) -> str:
    if isinstance(exc, RateLimitError):
        return RATE_LIMITED
    if isinstance(exc, httpx.TimeoutException):
        return TIMEOUT
    return ERROR


async def _call_api(
    payload: dict,
    config: ConversionConfig,
    client: httpx.AsyncClient,
    endpoint: Endpoint,
    state: RunState | None,
) -> Reply:
    response = await client.post(endpoint.url, json=payload, headers=endpoint.headers)

    status = response.status_code
    if status == 401:
        raise FatalAPIError(f"Invalid API key (HTTP 401) for {endpoint.label}.")
    if status == 402:
        raise FatalAPIError(f"Insufficient credits on {endpoint.label} account (HTTP 402).")
    if status == 403:
        raise FatalAPIError(f"Access denied by {endpoint.label} (HTTP 403): {_error_detail(response)}")
    if status == 404:
        raise FatalAPIError(
            f"Model not found on {endpoint.label} (HTTP 404). "
            f"Check that '{config.model}' is a valid model ID with vision support."
        )
    if status in (400, 413, 422):
        message = (
            f"Bad request to {endpoint.label} (HTTP {status}) for model '{config.model}': "
            f"{_error_detail(response)}"
        )
        # Before any page has succeeded a 400 almost always means the request shape
        # or the model is wrong, so stop. After that it is about this page only.
        if state is None or not state.any_success:
            raise FatalAPIError(message)
        raise PageAPIError(message)
    if status == 429:
        retry_after = response.headers.get("retry-after")
        try:
            wait = float(retry_after) if retry_after else None
        except ValueError:
            wait = None
        raise RateLimitError("Rate limited (HTTP 429).", retry_after=wait)

    response.raise_for_status()

    reply = _parse_response(response.json(), endpoint)
    if not reply.text:
        raise EmptyResponseError("Empty content in LLM response.")
    return reply
