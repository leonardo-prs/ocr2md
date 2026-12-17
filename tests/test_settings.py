"""Configuration: provider and model selection, API routing, key lookup, safety rules."""
import pytest

from ocr2md import settings
from ocr2md.settings import ConfigError

GO = "https://opencode.ai/inference/go/openai/v1"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """No real config, environment keys or credential store."""
    monkeypatch.setenv("OCR2MD_CONFIG", str(tmp_path / "config.toml"))
    for var in ("OPENCODE_GO_API_KEY", "OPENROUTER_API_KEY", "OCR2MD_API_KEY",
                "OCR2MD_PROVIDER", "OCR2MD_MODEL"):
        monkeypatch.delenv(var, raising=False)
    store: dict[str, str] = {}
    monkeypatch.setattr(settings, "keyring_get", store.get)
    monkeypatch.setattr(settings, "keyring_set", store.__setitem__)
    return store


@pytest.mark.parametrize("model", ["muse-spark-1.3-contributor", "gpt-6-luna", "gpt-5.6-luna", "grok-4.7"])
def test_responses_models(model):
    sel = settings.select("opencode-go", model, {})
    assert sel.api == "responses" and sel.provider.base_url == GO


@pytest.mark.parametrize("model", ["longcat-2.5-preview-free", "kimi-k2.6", "glm-5.3-flash", "brand-new-model"])
def test_chat_models(model):
    assert settings.select("opencode-go", model, {}).api == "chat"


def test_unsupported_api_is_a_clear_error():
    with pytest.raises(ConfigError, match="does not speak"):
        settings.select("opencode-go", "qwen3.8-flash", {})


def test_default_is_opencode_go_with_muse():
    sel = settings.select(config={})
    assert (sel.provider.name, sel.model, sel.api) == ("opencode-go", "muse-spark-1.3-contributor", "responses")


def test_config_and_environment_choose_the_model(monkeypatch):
    cfg = {"providers": {"opencode-go": {"model": "longcat-2.5-preview-free"}}}
    assert settings.select(config=cfg).model == "longcat-2.5-preview-free"
    monkeypatch.setenv("OCR2MD_MODEL", "gpt-6-luna")
    assert settings.select(config=cfg).model == "gpt-6-luna"
    assert settings.select(model="kimi-k2.6", config=cfg).model == "kimi-k2.6"


def test_custom_provider_and_model_api_override():
    cfg = {"provider": "local", "providers": {"local": {
        "base_url": "http://localhost:8000/v1/", "model": "qwen-vl", "models": {"qwen-vl": "responses"}}}}
    sel = settings.select(config=cfg)
    assert sel.provider.base_url == "http://localhost:8000/v1"
    assert sel.api == "responses"
    assert sel.provider.api_key_env == "LOCAL_API_KEY"


def test_keys_only_over_https():
    cfg = {"providers": {"remote": {"base_url": "http://example.com/v1", "model": "m"}}}
    with pytest.raises(ConfigError, match="HTTPS"):
        settings.select("remote", None, cfg)
    cfg["providers"]["remote"]["allow_http"] = True
    assert settings.select("remote", None, cfg).provider.base_url == "http://example.com/v1"


def test_unknown_provider_lists_known_ones():
    with pytest.raises(ConfigError, match="opencode-go"):
        settings.select("nope", None, {})


def test_key_precedence(isolated, monkeypatch):
    prov = settings.get_provider("opencode-go", {"providers": {"opencode-go": {"api_key": "from-config-0000"}}})
    assert settings.resolve_api_key(prov) == ("from-config-0000", "config file")
    isolated["opencode-go"] = "from-store-00000"
    assert settings.resolve_api_key(prov)[1] == "credential store"
    monkeypatch.setenv("OCR2MD_API_KEY", "generic-env-0000")
    assert settings.resolve_api_key(prov)[1] == "env OCR2MD_API_KEY"
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "provider-env-000")
    assert settings.resolve_api_key(prov) == ("provider-env-000", "env OPENCODE_GO_API_KEY")
    assert settings.resolve_api_key(prov, "explicit")[1] == "argument"


def test_missing_key_explains_how_to_set_it():
    prov = settings.get_provider("opencode-go", {})
    with pytest.raises(ConfigError, match="ocr2md auth set opencode-go"):
        settings.resolve_api_key(prov)


def test_config_round_trip(tmp_path):
    cfg = {}
    settings.set_value(cfg, "providers.opencode-go.model", "gpt-6-luna")
    settings.set_value(cfg, "provider", "opencode-go")
    path = settings.save_config(cfg)
    assert path == tmp_path / "config.toml"
    assert settings.load_config() == cfg
    assert settings.unset_value(cfg, "providers.opencode-go.model")
    assert not settings.unset_value(cfg, "providers.opencode-go.model")


def test_mask_never_shows_the_whole_key():
    assert settings.mask("sk-1234567890abcdef") == "sk-1...cdef"
    assert settings.mask("short") == "***"


def test_config_lives_in_dot_config_on_every_system(monkeypatch, tmp_path):
    monkeypatch.delenv("OCR2MD_CONFIG")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(settings.Path, "home", lambda: tmp_path)
    assert settings.config_path() == tmp_path / ".config" / "ocr2md" / "config.toml"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert settings.config_path() == tmp_path / "xdg" / "ocr2md" / "config.toml"
