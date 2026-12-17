"""Built-in providers and what is known about their models.

The model table for opencode Go comes from https://opencode.ai/v2/docs/console/go/
(prices per 1M tokens, October 2026). Image support is only marked where it was
verified; ``None`` means unknown. Users add or override models in their config.
"""

from __future__ import annotations

from dataclasses import dataclass, field

RESPONSES, CHAT, MESSAGES = "responses", "chat", "messages"
SUPPORTED_APIS = (RESPONSES, CHAT)


@dataclass(frozen=True)
class ModelInfo:
    id: str
    api: str                       # responses | chat | messages (messages: not supported)
    vision: bool | None = None     # accepts images; None = unknown
    price_in: float | None = None  # USD per 1M input tokens
    price_out: float | None = None
    price_cached: float | None = None
    trains_on_data: bool = False   # provider may train on prompts and completions
    note: str = ""


@dataclass(frozen=True)
class ProviderPreset:
    name: str
    base_url: str                  # OpenAI-style base; /responses or /chat/completions is appended
    api_key_env: str               # environment variable checked first for the key
    model: str | None              # default model
    default_api: str = CHAT        # for models not in the table
    models_url: str | None = None  # live model list (GET, OpenAI format)
    session_header: bool = False   # send x-opencode-session (opencode requires it)
    signup_url: str = ""
    models: dict[str, ModelInfo] = field(default_factory=dict)


def _table(*rows: ModelInfo) -> dict[str, ModelInfo]:
    return {m.id: m for m in rows}


_CONTRIB = "discounted in exchange for training on your data; do not send confidential documents"

OPENCODE_GO = ProviderPreset(
    name="opencode-go",
    base_url="https://opencode.ai/inference/go/openai/v1",
    api_key_env="OPENCODE_GO_API_KEY",
    model="muse-spark-1.3-contributor",
    models_url="https://opencode.ai/inference/go/v1/models",
    session_header=True,
    signup_url="https://opencode.ai/console",
    models=_table(
        ModelInfo("muse-spark-1.3-contributor", RESPONSES, True, 0.10, 0.20, 0.002, True,
                  "default; tuned and benchmarked; " + _CONTRIB),
        ModelInfo("muse-spark-1.2-contributor", RESPONSES, None, 0.10, 0.20, 0.002, True, _CONTRIB),
        ModelInfo("gpt-6-luna", RESPONSES, None, 0.10, 0.50),
        ModelInfo("gpt-5.6-luna", RESPONSES, None, 0.20, 1.20),
        ModelInfo("grok-4.7", RESPONSES, None, 2.00, 6.00),
        ModelInfo("grok-4.6", RESPONSES, None, 2.00, 6.00),
        ModelInfo("longcat-2.5-preview-free", CHAT, True, 0.0, 0.0, note="free for a limited time; good for tests; slow"),
        ModelInfo("cat-jam-free", CHAT, False, 0.0, 0.0, note="text only"),
        ModelInfo("omen-alpha", CHAT, True, note="price not published"),
        ModelInfo("glm-5.3-flash", CHAT, None, 0.15, 0.50),
        ModelInfo("glm-5.3", CHAT, None, 1.40, 4.40),
        ModelInfo("glm-5.2", CHAT, None, 1.40, 4.40),
        ModelInfo("kimi-k3", CHAT, None, 3.00, 15.00),
        ModelInfo("kimi-k2.7-code", CHAT, None, 0.95, 4.00),
        ModelInfo("kimi-k2.6", CHAT, None, 0.95, 4.00),
        ModelInfo("longcat-2.0", CHAT, None, 0.30, 1.20),
        ModelInfo("deepseek-v4.1-flash", CHAT, None, 0.15, 0.60, note="off-peak price; peak is 2x"),
        ModelInfo("deepseek-v4-pro", CHAT, None, 0.66, 1.98, note="off-peak price; peak is 2x"),
        ModelInfo("mimo-v2.6-flash", CHAT, None, 0.14, 0.28),
        ModelInfo("mimo-v2.6-pro", CHAT, None, 0.435, 0.87),
        ModelInfo("mimo-v2.5", CHAT, None, 0.14, 0.28),
        ModelInfo("mimo-v2.5-pro", CHAT, None, 0.435, 0.87),
        ModelInfo("hy4-preview", CHAT, None, 0.834, 2.501),
        ModelInfo("hy3", CHAT, None, 0.14, 0.58),
        ModelInfo("space-bunny", CHAT, None, 0.15, 0.60),
        ModelInfo("step-5-preview", CHAT, None, 1.00, 2.70),
        ModelInfo("claude-haiku-5-5", MESSAGES, None, 0.10, 0.50),
        ModelInfo("minimax-m3", MESSAGES, None, 0.30, 1.20),
        ModelInfo("minimax-m2.7", MESSAGES, None, 0.30, 1.20),
        ModelInfo("qwen3.8-max", MESSAGES, None, 2.00, 6.00),
        ModelInfo("qwen3.8-flash", MESSAGES, None, 0.15, 0.47),
        ModelInfo("qwen3.7-plus", MESSAGES, None, 0.40, 1.60),
        ModelInfo("gemini-4-argon-contributor", "google", None, 4.00, 20.00, trains_on_data=True,
                  note="Google API format, not supported"),
    ),
)

OPENROUTER = ProviderPreset(
    name="openrouter",
    base_url="https://openrouter.ai/api/v1",
    api_key_env="OPENROUTER_API_KEY",
    model=None,
    models_url="https://openrouter.ai/api/v1/models",
    signup_url="https://openrouter.ai/keys",
)

PRESETS: dict[str, ProviderPreset] = {p.name: p for p in (OPENCODE_GO, OPENROUTER)}
DEFAULT_PROVIDER = OPENCODE_GO.name

# opencode serves these families on Responses; used for models not in the table.
_RESPONSES_PREFIXES = ("muse-spark", "gpt-", "grok-")
_MESSAGES_PREFIXES = ("claude-", "qwen", "minimax-")


def guess_api(provider: str, model: str) -> str | None:
    """Protocol for a model missing from the table, from its family name (opencode only)."""
    if not provider.startswith("opencode"):
        return None
    name = model.lower()
    if name.startswith(_RESPONSES_PREFIXES):
        return RESPONSES
    if name.startswith(_MESSAGES_PREFIXES):
        return MESSAGES
    return None


# Rough per-page token figures used for --dry-run estimates (muse-spark, measured).
PROMPT_TOKENS = 2300          # system prompt, cached after the first page of a run
PIXELS_PER_IMAGE_TOKEN = 784
MAX_IMAGE_TOKENS = 4040
OUTPUT_TOKENS_PER_CHAR = 0.30  # output tokens per character of text layer
DEFAULT_OUTPUT_TOKENS = 700    # pages without a text layer
