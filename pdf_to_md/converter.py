"""Low-level page conversion: one image → Markdown via OpenRouter."""

import asyncio
import base64
import logging

import httpx

from .models import ConversionConfig, PageResult
from .prompts import OCR_SYSTEM_PROMPT, SYSTEM_PROMPT, build_ocr_prompt, build_prompt
from .throttle import AdaptiveThrottler

logger = logging.getLogger(__name__)

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

# Retry delays (seconds) on transient errors — 429s are handled by the
# throttler, but we still retry them here so the page doesn't just fail.
_RETRY_DELAYS = [2, 4, 8]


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

    Parameters
    ----------
    image_bytes:
        PNG (or other image) bytes for the page.
    grounding_text:
        Text layer extracted from the PDF page (may be empty string).
    config:
        Conversion configuration.
    page_num:
        1-based page number (used for logging and the PageResult).
    mime_type:
        MIME type of image_bytes (default: image/png).
    throttler:
        Optional AdaptiveThrottler instance.  When provided, 429 responses
        are reported back to it so it can adjust concurrency in real time.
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
            # Tell the throttler so it can reduce concurrency globally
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

    if config.ocr_mode:
        system = OCR_SYSTEM_PROMPT
        prompt_text = build_ocr_prompt()
    else:
        system = SYSTEM_PROMPT
        prompt_text = build_prompt(grounding_text if config.grounding else None)

    payload = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": image_url}},
                    {"type": "text", "text": prompt_text},
                ],
            },
        ],
    }

    headers = {
        "Authorization": f"Bearer {config.api_key}",
        "HTTP-Referer": "pdf-to-md-converter",
        "Content-Type": "application/json",
    }

    async with httpx.AsyncClient(timeout=120.0) as client:
        response = await client.post(OPENROUTER_URL, json=payload, headers=headers)

    if response.status_code == 401:
        raise FatalAPIError("Invalid API key (HTTP 401).")
    if response.status_code == 402:
        raise FatalAPIError("Insufficient credits on OpenRouter account (HTTP 402).")
    if response.status_code == 404:
        raise FatalAPIError(
            f"Model not found on OpenRouter (HTTP 404). "
            f"Check that '{config.model}' is a valid model ID with vision support "
            f"at https://openrouter.ai/models"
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
