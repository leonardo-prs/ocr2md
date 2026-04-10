import asyncio
import base64
import logging

import httpx
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
    RetryError,
)

from .models import ConversionConfig, PageResult
from .prompts import SYSTEM_PROMPT, build_prompt

logger = logging.getLogger(__name__)

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


class FatalAPIError(Exception):
    """Non-retryable API error (401, 402)."""


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (429, 500, 502, 503, 504)
    if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError)):
        return True
    return False


async def convert_page(
    image_bytes: bytes,
    grounding_text: str,
    config: ConversionConfig,
    page_num: int,
) -> PageResult:
    """Convert a single page image + grounding text to Markdown via OpenRouter."""
    try:
        content = await _call_with_retry(image_bytes, grounding_text, config)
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
) -> str:
    # tenacity retry decorator cannot easily wrap an async closure with
    # external state, so we use a manual retry loop for clarity.
    last_exc: Exception | None = None
    delays = [2, 4, 8]

    for attempt, delay in enumerate(delays, start=1):
        try:
            return await _call_api(image_bytes, grounding_text, config)
        except FatalAPIError:
            raise
        except Exception as exc:
            if not _is_retryable(exc):
                raise
            last_exc = exc
            if attempt < len(delays):
                logger.warning(
                    "Retryable error (attempt %d/%d): %s. Waiting %ds…",
                    attempt,
                    len(delays),
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

    raise last_exc  # type: ignore[misc]


async def _call_api(
    image_bytes: bytes,
    grounding_text: str,
    config: ConversionConfig,
) -> str:
    b64 = base64.b64encode(image_bytes).decode()
    image_url = f"data:image/png;base64,{b64}"

    prompt_text = build_prompt(grounding_text if config.grounding else None)

    payload = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": image_url},
                    },
                    {
                        "type": "text",
                        "text": prompt_text,
                    },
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
    if response.status_code == 429:
        error = httpx.HTTPStatusError(
            "Rate limited (HTTP 429)", request=response.request, response=response
        )
        raise error

    response.raise_for_status()

    data = response.json()
    choices = data.get("choices", [])
    if not choices:
        raise ValueError("Empty choices in LLM response.")

    content = choices[0].get("message", {}).get("content", "")
    if not content:
        raise ValueError("Empty content in LLM response.")

    return content.strip()
