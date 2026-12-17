"""User configuration and credentials.

Where things live
-----------------
- Settings: one TOML file, ``~/.config/ocr2md/config.toml`` on every system
  (``$XDG_CONFIG_HOME`` is honoured), or the file named by ``OCR2MD_CONFIG``.
  It holds no secret unless the user puts one there.
- API keys, first match wins:
    1. the ``api_key`` argument (Python API only; the CLI has no key flag, so keys
       never land in shell history or the process list);
    2. the provider's environment variable (``OPENCODE_GO_API_KEY``, …), then
       ``OCR2MD_API_KEY``;
    3. the operating system's credential store (Windows Credential Manager, macOS
       Keychain, Linux Secret Service), written by ``ocr2md auth set``;
    4. ``api_key`` in the config file (discouraged; the file is made private).

Nothing is read from the current directory, and no ``.env`` file is loaded: a
config or env file in a downloaded folder could otherwise point your key at
someone else's server.

A key is only ever sent to the base URL of the provider it belongs to, and only
over HTTPS (plain HTTP is allowed for localhost).
"""

from __future__ import annotations

import os
import stat
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from . import catalog
from .catalog import CHAT, SUPPORTED_APIS, ModelInfo

APP = "ocr2md"
CONFIG_ENV = "OCR2MD_CONFIG"
GENERIC_KEY_ENV = "OCR2MD_API_KEY"
KEYRING_SERVICE = APP


class ConfigError(ValueError):
    """Bad or incomplete configuration. The message says how to fix it."""


# ---------------------------------------------------------------------------
# Config file
# ---------------------------------------------------------------------------

def config_path() -> Path:
    """``OCR2MD_CONFIG``, else ``$XDG_CONFIG_HOME/ocr2md/config.toml``, else
    ``~/.config/ocr2md/config.toml`` (the same place on Windows, macOS and Linux)."""
    override = os.environ.get(CONFIG_ENV)
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base).expanduser() / APP / "config.toml"


def cache_dir() -> Path:
    from platformdirs import user_cache_dir
    return Path(user_cache_dir(APP, appauthor=False))


def load_config(path: Path | None = None) -> dict:
    path = path or config_path()
    if not path.exists():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc


def save_config(data: dict, path: Path | None = None) -> Path:
    import tomli_w
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tomli_w.dumps(data), encoding="utf-8")
    _make_private(path)
    return path


def _make_private(path: Path) -> None:
    if sys.platform != "win32":  # Windows profiles are private to the user already
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)


def set_value(data: dict, dotted: str, value) -> None:
    """``set_value(cfg, "providers.opencode-go.model", "x")``."""
    keys = dotted.split(".")
    node = data
    for k in keys[:-1]:
        node = node.setdefault(k, {})
        if not isinstance(node, dict):
            raise ConfigError(f"'{k}' in '{dotted}' is not a table.")
    node[keys[-1]] = value


def unset_value(data: dict, dotted: str) -> bool:
    keys = dotted.split(".")
    node = data
    for k in keys[:-1]:
        node = node.get(k)
        if not isinstance(node, dict):
            return False
    return node.pop(keys[-1], None) is not None


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------

@dataclass
class Provider:
    name: str
    base_url: str
    api_key_env: str
    model: str | None
    default_api: str = CHAT
    models_url: str | None = None
    session_header: bool = False
    signup_url: str = ""
    allow_http: bool = False
    models: dict[str, ModelInfo] = field(default_factory=dict)
    api_key_in_config: str | None = None

    def model_info(self, model: str) -> ModelInfo | None:
        return self.models.get(model)

    def api_for(self, model: str) -> str:
        info = self.models.get(model)
        if info is not None:
            return info.api
        return catalog.guess_api(self.name, model) or self.default_api


def provider_names(config: dict) -> list[str]:
    return sorted(set(catalog.PRESETS) | set(config.get("providers", {})))


def get_provider(name: str, config: dict) -> Provider:
    preset = catalog.PRESETS.get(name)
    section = config.get("providers", {}).get(name, {})
    if preset is None and not section:
        known = ", ".join(provider_names(config))
        raise ConfigError(
            f"Unknown provider '{name}'. Known: {known}. Add one with "
            f"`ocr2md config set providers.{name}.base_url https://.../v1`."
        )
    models = dict(preset.models) if preset else {}
    for model_id, spec in (section.get("models") or {}).items():
        if isinstance(spec, str):
            spec = {"api": spec}
        base = models.get(model_id)
        models[model_id] = ModelInfo(
            id=model_id,
            api=spec.get("api", base.api if base else section.get("api", CHAT)),
            vision=spec.get("vision", base.vision if base else None),
            price_in=spec.get("price_in", base.price_in if base else None),
            price_out=spec.get("price_out", base.price_out if base else None),
            price_cached=spec.get("price_cached", base.price_cached if base else None),
            trains_on_data=spec.get("trains_on_data", base.trains_on_data if base else False),
            note=spec.get("note", base.note if base else ""),
        )
    base_url = section.get("base_url") or (preset.base_url if preset else "")
    if not base_url:
        raise ConfigError(f"Provider '{name}' has no base_url. Set providers.{name}.base_url in the config.")
    provider = Provider(
        name=name,
        base_url=base_url.rstrip("/"),
        api_key_env=section.get("api_key_env") or (preset.api_key_env if preset else _env_name(name)),
        model=section.get("model") or (preset.model if preset else None),
        default_api=section.get("api") or (preset.default_api if preset else CHAT),
        models_url=section.get("models_url") or (preset.models_url if preset else f"{base_url.rstrip('/')}/models"),
        session_header=section.get("session_header", preset.session_header if preset else "opencode.ai" in base_url),
        signup_url=preset.signup_url if preset else "",
        allow_http=bool(section.get("allow_http", False)),
        models=models,
        api_key_in_config=section.get("api_key"),
    )
    check_base_url(provider)
    return provider


def _env_name(provider: str) -> str:
    return provider.upper().replace("-", "_") + "_API_KEY"


def check_base_url(provider: Provider) -> None:
    url = urlparse(provider.base_url)
    if url.scheme == "https":
        return
    local = url.hostname in ("localhost", "127.0.0.1", "::1")
    if url.scheme == "http" and (local or provider.allow_http):
        return
    raise ConfigError(
        f"Provider '{provider.name}' uses {provider.base_url}. API keys are only sent over "
        "HTTPS (plain HTTP is allowed for localhost, or with providers."
        f"{provider.name}.allow_http = true)."
    )


@dataclass
class Selection:
    """What a run uses: the provider, the model and how to call it."""
    provider: Provider
    model: str
    api: str
    info: ModelInfo | None


def select(provider: str | None = None, model: str | None = None, config: dict | None = None) -> Selection:
    config = load_config() if config is None else config
    name = provider or os.environ.get("OCR2MD_PROVIDER") or config.get("provider") or catalog.DEFAULT_PROVIDER
    prov = get_provider(name, config)
    mdl = model or os.environ.get("OCR2MD_MODEL") or prov.model
    if not mdl:
        raise ConfigError(
            f"No model chosen for provider '{name}'. Pass --model, or set one with "
            f"`ocr2md config set providers.{name}.model <id>` (see `ocr2md models`)."
        )
    api = prov.api_for(mdl)
    if api not in SUPPORTED_APIS:
        raise ConfigError(
            f"Model '{mdl}' is served on the '{api}' API, which ocr2md does not speak "
            "(only OpenAI Responses and Chat Completions). Pick another model."
        )
    return Selection(prov, mdl, api, prov.model_info(mdl))


# ---------------------------------------------------------------------------
# API keys
# ---------------------------------------------------------------------------

def keyring_get(provider: str) -> str | None:
    try:
        import keyring
        return keyring.get_password(KEYRING_SERVICE, provider)
    except Exception:  # no backend (headless Linux), locked store, …
        return None


def keyring_set(provider: str, key: str) -> None:
    import keyring
    keyring.set_password(KEYRING_SERVICE, provider, key)


def keyring_delete(provider: str) -> bool:
    try:
        import keyring
        keyring.delete_password(KEYRING_SERVICE, provider)
        return True
    except Exception:
        return False


def resolve_api_key(provider: Provider, api_key: str | None = None) -> tuple[str, str]:
    """``(key, source)``; raises ConfigError with setup instructions when none is found."""
    if api_key:
        return api_key, "argument"
    for env in (provider.api_key_env, GENERIC_KEY_ENV):
        value = os.environ.get(env, "").strip()
        if value:
            return value, f"env {env}"
    stored = keyring_get(provider.name)
    if stored:
        return stored, "credential store"
    if provider.api_key_in_config:
        return provider.api_key_in_config, "config file"
    hint = f" Get a key at {provider.signup_url}." if provider.signup_url else ""
    raise ConfigError(
        f"No API key for provider '{provider.name}'.{hint} Then either:\n"
        f"  ocr2md auth set {provider.name}          (stores it in the OS credential store)\n"
        f"  or set the environment variable {provider.api_key_env}"
    )


def key_status(provider: Provider) -> tuple[str | None, str]:
    try:
        key, source = resolve_api_key(provider)
        return mask(key), source
    except ConfigError:
        return None, "not set"


def mask(key: str) -> str:
    return key[:4] + "..." + key[-4:] if len(key) > 12 else "***"
