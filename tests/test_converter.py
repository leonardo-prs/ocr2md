"""Protocol-level tests for converter.py. Uses httpx.MockTransport, so no network."""
import asyncio
import base64
import json

import httpx
import pytest

import ocr2md.converter as conv
from ocr2md import settings
from ocr2md.converter import (
    FatalAPIError,
    convert_page,
    endpoint_url,
    load_prompt,
    make_endpoint,
)
from ocr2md.models import ConversionConfig

IMG = b"\x89PNG fake"
MUSE = "muse-spark-1.3-contributor"


@pytest.fixture(autouse=True)
def _no_real_backoff(monkeypatch):
    monkeypatch.setattr(conv, "_RETRY_DELAYS", [0.001, 0.001, 0.001, 0.001])


def make_config(provider="opencode-go", model=MUSE, **kw) -> ConversionConfig:
    """A run config resolved the way the API does it, from built-in presets."""
    sel = settings.select(provider, model, config={})
    return ConversionConfig(
        api_key="k", model=sel.model, base_url=sel.provider.base_url, api=sel.api,
        provider=sel.provider.name, session_header=sel.provider.session_header,
        session_id="sess-123", **kw,
    )


def run_page(handler, config, page_num=1, grounding="", prompt="SYSTEM RULES"):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await convert_page(
                IMG, grounding, config, page_num,
                client=client, endpoint=make_endpoint(config),
                system_prompt=prompt, mime_type="image/png",
            )
    return asyncio.run(go())


def chat_ok(text="# Titulo", finish="stop"):
    def handler(req):
        return httpx.Response(200, json={"choices": [
            {"message": {"content": text}, "finish_reason": finish}]})
    return handler


def responses_ok(text="# Titulo", status="completed"):
    def handler(req):
        return httpx.Response(200, json={"status": status, "output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "content": [{"type": "output_text", "text": text}]},
        ]})
    return handler


# ── URL ──────────────────────────────────────────────────────────────────────

def test_endpoint_url_appends_the_api_path():
    assert endpoint_url(make_config()) == "https://opencode.ai/inference/go/openai/v1/responses"
    assert endpoint_url(make_config(model="longcat-2.5-preview-free")) ==         "https://opencode.ai/inference/go/openai/v1/chat/completions"


# ── headers ──────────────────────────────────────────────────────────────────

def test_opencode_headers():
    ep = make_endpoint(make_config(provider="opencode-go", model=MUSE))
    assert ep.headers["User-Agent"].startswith("ocr2md/")
    assert ep.headers["x-opencode-session"] == "sess-123"
    assert ep.responses_api is True


def test_openrouter_headers():
    ep = make_endpoint(make_config(provider="openrouter", model="google/gemini"))
    assert ep.headers["X-Title"] == "ocr2md"
    assert "x-opencode-session" not in ep.headers
    assert ep.responses_api is False


# ── request shape ────────────────────────────────────────────────────────────

def test_responses_request_shape():
    seen = {}

    def capture(req):
        seen["body"] = json.loads(req.content)
        seen["headers"] = req.headers
        return responses_ok()(req)

    out = run_page(capture, make_config(provider="opencode-go", model=MUSE))
    body = seen["body"]
    assert body["instructions"] == "SYSTEM RULES"
    assert body["input"][0]["content"][0]["type"] == "input_image"
    assert body["input"][0]["content"][1]["type"] == "input_text"
    assert body["reasoning"] == {"effort": "minimal"}
    assert body["temperature"] == 0 and body["store"] is False
    assert body["max_output_tokens"] == 16384
    assert seen["headers"]["x-opencode-session"] == "sess-123"
    assert out.content == "# Titulo" and not out.failed


def test_chat_request_shape_puts_rules_in_system_role():
    seen = {}

    def capture(req):
        seen["body"] = json.loads(req.content)
        return chat_ok()(req)

    run_page(capture, make_config(provider="openrouter", model="google/gemini"))
    body = seen["body"]
    assert body["messages"][0] == {"role": "system", "content": "SYSTEM RULES"}
    assert body["messages"][1]["content"][0]["type"] == "image_url"
    assert body["messages"][1]["content"][1]["text"].startswith("Transcribe")
    assert "reasoning" not in body
    assert body["max_tokens"] == 16384 and body["temperature"] == 0


def test_image_is_sent_as_base64_data_url():
    seen = {}

    def capture(req):
        seen["body"] = json.loads(req.content)
        return chat_ok()(req)

    run_page(capture, make_config(provider="openrouter", model="google/gemini"))
    url = seen["body"]["messages"][1]["content"][0]["image_url"]["url"]
    assert url == "data:image/png;base64," + base64.b64encode(IMG).decode()


def test_grounding_text_goes_to_user_turn_only():
    seen = {}

    def capture(req):
        seen["body"] = json.loads(req.content)
        return chat_ok()(req)

    run_page(capture, make_config(provider="openrouter", model="google/gemini"), grounding="Receita 42")
    body = seen["body"]
    assert "Receita 42" in body["messages"][1]["content"][1]["text"]
    assert body["messages"][0]["content"] == "SYSTEM RULES"


# ── truncation ───────────────────────────────────────────────────────────────

def test_chat_length_finish_is_truncated():
    out = run_page(chat_ok(finish="length"), make_config(provider="openrouter", model="google/gemini"))
    assert out.truncated and "TRUNCATED" in out.content


def test_responses_incomplete_is_truncated():
    out = run_page(responses_ok(status="incomplete"),
                   make_config(provider="opencode-go", model=MUSE))
    assert out.truncated


# ── errors ───────────────────────────────────────────────────────────────────

def _status(code, headers=None):
    def handler(req):
        return httpx.Response(code, json={"error": {"message": "nope"}}, headers=headers or {})
    return handler


@pytest.mark.parametrize("code", [400, 401, 403, 404])
def test_client_errors_are_fatal(code):
    with pytest.raises(FatalAPIError):
        run_page(_status(code), make_config(provider="opencode-go", model=MUSE))


def test_400_after_a_success_fails_only_that_page():
    state = conv.RunState(any_success=True)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(_status(400))) as client:
            cfg = make_config(provider="openrouter", model="google/gemini")
            return await convert_page(IMG, "", cfg, 7, client=client, endpoint=make_endpoint(cfg),
                                      system_prompt="S", state=state)
    out = asyncio.run(go())
    assert out.failed and "HTTP 400" in out.error


def test_responses_usage_is_recorded():
    def handler(req):
        return httpx.Response(200, json={"status": "completed", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": "x"}]}],
            "usage": {"input_tokens": 4000, "input_tokens_details": {"cached_tokens": 2500},
                      "output_tokens": 700, "output_tokens_details": {"reasoning_tokens": 30}}})
    out = run_page(handler, make_config(provider="opencode-go", model=MUSE))
    assert (out.input_tokens, out.cached_tokens, out.output_tokens, out.reasoning_tokens) ==         (4000, 2500, 700, 30)


def test_429_then_success_recovers():
    calls = {"n": 0}

    def flaky(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "0"}, json={"error": {"message": "slow"}})
        return chat_ok("recovered")(req)

    out = run_page(flaky, make_config(provider="openrouter", model="google/gemini"))
    assert out.content == "recovered" and not out.failed and calls["n"] == 2


def test_persistent_5xx_fails_the_page_not_the_run():
    out = run_page(lambda req: httpx.Response(500, text="boom"), make_config(provider="openrouter", model="google/gemini"))
    assert out.failed and "CONVERSION_FAILED" in out.content and out.error


def test_empty_content_fails_the_page_with_reason():
    out = run_page(chat_ok(text="   "), make_config(provider="openrouter", model="google/gemini"))
    assert out.failed and "Empty" in (out.error or "")


def test_bundled_prompt_is_loaded():
    assert "Universal Document Transcription Prompt" in load_prompt()
