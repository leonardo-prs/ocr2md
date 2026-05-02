"""Low-level page conversion: one image → Markdown via OpenRouter."""

import asyncio
import base64
import logging
from pathlib import Path

import httpx

from .models import ConversionConfig, PageResult
from .throttle import AdaptiveThrottler

logger = logging.getLogger(__name__)

_DEFAULT_OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

# Default base URLs for known providers
_PROVIDER_DEFAULTS: dict[str, str] = {
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "opencode-go": "https://opencode.ai/zen/go/v1/chat/completions",
    "opencode-zen": "https://opencode.ai/zen/v1/chat/completions",
}

# Retry delays (seconds) on transient errors — 429s are handled by the
# throttler, but we still retry them here so the page doesn't just fail.
_RETRY_DELAYS = [2, 4, 8]

# Fallback minimal system prompt (only used if prompt.md has no system section)
_SYSTEM_PROMPT = (
    "You are a precise document transcription engine. "
    "Convert the provided image into clean, faithful, structured Markdown."
)


def _detect_provider(url: str) -> str:
    """Infer provider name from the API base URL."""
    lowered = url.lower()
    if "openrouter.ai" in lowered:
        return "openrouter"
    if "opencode.ai" in lowered:
        return "opencode-go"
    return "generic"


def _resolve_api_url(config: ConversionConfig) -> str:
    """Return the full chat-completions URL to use."""
    if config.base_url is not None:
        return config.base_url
    if config.provider is not None and config.provider.lower() in _PROVIDER_DEFAULTS:
        return _PROVIDER_DEFAULTS[config.provider.lower()]
    return _DEFAULT_OPENROUTER_URL


def _build_headers(config: ConversionConfig) -> dict[str, str]:
    """Build request headers tailored to the detected provider."""
    provider = _detect_provider(_resolve_api_url(config))
    headers: dict[str, str] = {
        "Authorization": f"Bearer {config.api_key}",
        "Content-Type": "application/json",
    }
    if provider == "openrouter":
        headers["HTTP-Referer"] = "pdf-to-md-converter"
    return headers


def _resolve_prompt_path(config: ConversionConfig) -> Path:
    """Determine which prompt file to use.

    Priority:
    1. config.prompt_path (user override via --prompt)
    2. prompt.md in the current working directory
    3. prompt.md in the package directory (fallback for bundled installs)
    """
    if config.prompt_path is not None:
        return Path(config.prompt_path)

    # First, check the current working directory
    cwd_prompt = Path.cwd() / "prompt.md"
    if cwd_prompt.exists():
        return cwd_prompt

    # Fall back to the package directory
    pkg_dir = Path(__file__).resolve().parent
    project_root = pkg_dir.parent
    default_prompt = project_root / "prompt.md"
    return default_prompt


def _load_prompt(config: ConversionConfig) -> str:
    """Load the user prompt text from disk."""
    path = _resolve_prompt_path(config)
    if not path.exists():
        raise FileNotFoundError(
            f"Prompt file not found: {path}\n"
            f"Create a prompt.md in the project root, or pass --prompt / prompt_path=."
        )
    return path.read_text(encoding="utf-8").strip()


class FatalAPIError(Exception):
    """Non-retryable API error (401, 402, 404)."""


class RateLimitError(Exception):
    """HTTP 429 — caller should notify the throttler."""


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, RateLimitError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (500, 502, 503, 504)
    if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError)):
        return True
    return False


async def convert_page(
    image_bytes: bytes,
    grounding_text: str,
    config: ConversionConfig,
    page_num: int,
    mime_type: str = "image/png",
    throttler: AdaptiveThrottler | None = None,
) -> PageResult:
    """Convert a single pre-rendered page image to Markdown.

    The caller is responsible for rasterising the page *before* calling this
    function — rasterisation must happen outside the throttler slot so it does
    not consume a concurrency permit while doing local CPU work.
    """
    try:
        content = await _call_with_retry(
            image_bytes, grounding_text, config, mime_type, throttler
        )
        return PageResult(page_num=page_num, content=content)
    except FatalAPIError:
        raise
    except Exception as exc:
        logger.warning("Page %d failed after all retries: %s", page_num, exc)
        return PageResult(
            page_num=page_num,
            content=f"<!-- CONVERSION_FAILED page {page_num} -->",
            failed=True,
        )


async def _call_with_retry(
    image_bytes: bytes,
    grounding_text: str,
    config: ConversionConfig,
    mime_type: str,
    throttler: AdaptiveThrottler | None,
) -> str:
    last_exc: Exception | None = None

    for attempt, delay in enumerate(_RETRY_DELAYS, start=1):
        try:
            return await _call_api(image_bytes, grounding_text, config, mime_type)
        except FatalAPIError:
            raise
        except RateLimitError as exc:
            if throttler is not None:
                throttler.record_429()
            last_exc = exc
            if attempt < len(_RETRY_DELAYS):
                logger.warning(
                    "Rate limited (attempt %d/%d). Waiting %ds before retry…",
                    attempt, len(_RETRY_DELAYS), delay,
                )
                await asyncio.sleep(delay)
        except Exception as exc:
            if not _is_retryable(exc):
                raise
            last_exc = exc
            if attempt < len(_RETRY_DELAYS):
                logger.warning(
                    "Retryable error (attempt %d/%d): %s. Waiting %ds…",
                    attempt, len(_RETRY_DELAYS), exc, delay,
                )
                await asyncio.sleep(delay)

    raise last_exc  # type: ignore[misc]


async def _call_api(
    image_bytes: bytes,
    grounding_text: str,
    config: ConversionConfig,
    mime_type: str,
) -> str:
    b64 = base64.b64encode(image_bytes).decode()
    image_url = f"data:{mime_type};base64,{b64}"

    prompt_text = _load_prompt(config)

    # Inject grounding text if available and if the prompt references {grounding}
    if grounding_text and "{grounding}" in prompt_text:
        prompt_text = prompt_text.replace("{grounding}", grounding_text)

    payload = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": image_url}},
                    {"type": "text", "text": prompt_text},
                ],
            },
        ],
    }

    url = _resolve_api_url(config)
    headers = _build_headers(config)

    async with httpx.AsyncClient(timeout=120.0) as client:
        response = await client.post(url, json=payload, headers=headers)

    provider = _detect_provider(url)
    provider_label = provider.replace("-", " ").title()

    if response.status_code == 401:
        raise FatalAPIError("Invalid API key (HTTP 401).")
    if response.status_code == 402:
        raise FatalAPIError(f"Insufficient credits on {provider_label} account (HTTP 402).")
    if response.status_code == 404:
        raise FatalAPIError(
            f"Model not found on {provider_label} (HTTP 404). "
            f"Check that '{config.model}' is a valid model ID with vision support."
        )
    if response.status_code == 429:
        raise RateLimitError("Rate limited (HTTP 429).")

    response.raise_for_status()

    data = response.json()
    choices = data.get("choices", [])
    if not choices:
        raise ValueError("Empty choices in LLM response.")

    content = choices[0].get("message", {}).get("content", "")
    if not content:
        raise ValueError("Empty content in LLM response.")

    return content.strip()
