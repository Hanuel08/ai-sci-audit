"""Unit tests for the provider registry and provider-aware settings.

No network is used and no real API key is needed: environment variables are
controlled with ``monkeypatch`` and ``get_settings`` is given an explicit
``env_file`` that does not exist, so the real ``.env`` can never leak into
these tests.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sciaudit.analysis.providers import (
    PROVIDERS,
    available_providers,
    get_provider,
    resolve_api_key,
    resolve_base_url,
)
from sciaudit.config import (
    DEFAULT_BASE_URL,
    DEFAULT_FAST_MODEL,
    DEFAULT_FALLBACK_MODEL,
    DEFAULT_STRONG_MODEL,
    get_settings,
)

_EXPECTED_PROVIDERS = {
    "openrouter",
    "requesty",
    "google",
    "nvidia",
    "groq",
    "huggingface",
    "vercel",
    "mistral",
    "cohere",
    "cloudflare",
}

# Every variable that could influence get_settings(), including each
# provider's key variable. Names only - values are never inspected.
_LLM_ENV_VARS = {
    "LLM_PROVIDER",
    "LLM_MODEL",
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "LLM_MODEL_FAST",
    "LLM_MODEL_STRONG",
    "LLM_MODEL_FALLBACK",
    "LLM_FALLBACK_PROVIDER",
    "LLM_FALLBACK_MODEL",
    "CLOUDFLARE_ACCOUNT_ID",
} | {spec.api_key_env for spec in PROVIDERS.values()}


@pytest.fixture(autouse=True)
def clean_llm_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Remove every LLM variable so tests never see the developer's shell/.env."""
    for name in _LLM_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **env: str):
    """get_settings() with controlled env and a non-existent env_file."""
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return get_settings(env_file=tmp_path / "does-not-exist.env")


# --------------------------------------------------------------------- registry
def test_registry_entries_are_well_formed() -> None:
    assert PROVIDERS
    names = [spec.name for spec in PROVIDERS.values()]
    assert len(names) == len(set(names))
    assert sorted(PROVIDERS) == available_providers()
    for key, spec in PROVIDERS.items():
        assert key == spec.name
        assert spec.base_url
        assert spec.api_key_env


def test_registry_contains_the_expected_providers() -> None:
    assert set(PROVIDERS) == _EXPECTED_PROVIDERS
    assert PROVIDERS["openrouter"].default_model == DEFAULT_FAST_MODEL
    assert PROVIDERS["openrouter"].base_url == DEFAULT_BASE_URL


def test_cloudflare_requires_account_id_and_api_key_env() -> None:
    spec = PROVIDERS["cloudflare"]
    assert spec.api_key_env == "CLOUDFLARE_WORKERS_AI_API_KEY"
    assert "CLOUDFLARE_ACCOUNT_ID" in spec.requires
    assert "{account_id}" in spec.base_url


# ------------------------------------------------------------------ get_provider
def test_get_provider_is_case_insensitive() -> None:
    assert get_provider("OpenRouter") is PROVIDERS["openrouter"]
    assert get_provider("GROQ") is PROVIDERS["groq"]
    assert get_provider("  Cohere  ") is PROVIDERS["cohere"]


def test_get_provider_unknown_lists_available_names() -> None:
    with pytest.raises(ValueError) as excinfo:
        get_provider("definitely-not-a-provider")
    message = str(excinfo.value)
    assert "definitely-not-a-provider" in message
    for name in available_providers():
        assert name in message


# --------------------------------------------------------------- resolve_base_url
def test_resolve_base_url_override_wins() -> None:
    spec = get_provider("groq")
    assert resolve_base_url(spec, "https://example.test/v1", {}) == "https://example.test/v1"


def test_resolve_base_url_uses_registry_default() -> None:
    spec = get_provider("groq")
    assert resolve_base_url(spec, None, {}) == PROVIDERS["groq"].base_url


def test_resolve_base_url_substitutes_account_id() -> None:
    spec = get_provider("cloudflare")
    url = resolve_base_url(spec, None, {"CLOUDFLARE_ACCOUNT_ID": "acc-123"})
    assert url == "https://api.cloudflare.com/client/v4/accounts/acc-123/ai/v1"


def test_resolve_base_url_missing_required_var_raises() -> None:
    spec = get_provider("cloudflare")
    with pytest.raises(ValueError, match="CLOUDFLARE_ACCOUNT_ID"):
        resolve_base_url(spec, None, {})


def test_resolve_base_url_override_still_requires_provider_vars() -> None:
    spec = get_provider("cloudflare")
    with pytest.raises(ValueError, match="CLOUDFLARE_ACCOUNT_ID"):
        resolve_base_url(spec, "https://proxy.example.test/v1", {})


# ---------------------------------------------------------------- resolve_api_key
def test_resolve_api_key_explicit_wins() -> None:
    spec = get_provider("groq")
    assert resolve_api_key(spec, "explicit-key", {"GROQ_CLOUD_API_KEY": "env-key"}) == "explicit-key"


def test_resolve_api_key_uses_provider_var() -> None:
    spec = get_provider("groq")
    assert resolve_api_key(spec, None, {"GROQ_CLOUD_API_KEY": "env-key"}) == "env-key"


def test_resolve_api_key_absent_returns_none() -> None:
    spec = get_provider("groq")
    assert resolve_api_key(spec, None, {}) is None
    assert resolve_api_key(spec, None, {"GROQ_CLOUD_API_KEY": ""}) is None


def test_resolve_api_key_never_reads_another_provider_var() -> None:
    spec = get_provider("groq")
    assert resolve_api_key(spec, None, {"OPENROUTER_API_KEY": "other-key"}) is None


# ------------------------------------------------------------------- get_settings
def test_get_settings_legacy_defaults_unchanged(monkeypatch, tmp_path) -> None:
    settings = _settings(monkeypatch, tmp_path)
    assert settings.llm_provider == "openrouter"
    assert settings.llm_base_url == DEFAULT_BASE_URL
    assert settings.llm_model_fast == DEFAULT_FAST_MODEL
    assert settings.llm_model_strong == DEFAULT_STRONG_MODEL
    assert settings.llm_model_fallback == DEFAULT_FALLBACK_MODEL
    assert settings.llm_model == DEFAULT_FAST_MODEL
    assert settings.llm_api_key is None
    assert settings.api_key_configured is False
    assert settings.llm_fallback_provider is None
    assert settings.llm_fallback_model is None

    ids = settings.model_ids()
    assert ids["fast"] == DEFAULT_FAST_MODEL
    assert ids["strong"] == DEFAULT_STRONG_MODEL
    assert ids["fallback"] == DEFAULT_FALLBACK_MODEL
    assert ids["provider"] == "openrouter"
    assert ids["model"] == DEFAULT_FAST_MODEL


def test_get_settings_provider_groq_resolves_url_and_key(monkeypatch, tmp_path) -> None:
    settings = _settings(
        monkeypatch,
        tmp_path,
        LLM_PROVIDER="Groq",
        GROQ_CLOUD_API_KEY="test-groq-key",
    )
    assert settings.llm_provider == "groq"
    assert settings.llm_base_url == PROVIDERS["groq"].base_url
    assert settings.api_key_configured is True
    assert settings.llm_api_key is not None
    assert settings.llm_api_key.get_secret_value() == "test-groq-key"
    # Without LLM_MODEL the legacy model chain is untouched.
    assert settings.llm_model_fast == DEFAULT_FAST_MODEL
    assert settings.llm_model_strong == DEFAULT_STRONG_MODEL


def test_get_settings_llm_model_collapses_fast_and_strong(monkeypatch, tmp_path) -> None:
    settings = _settings(monkeypatch, tmp_path, LLM_MODEL="some/model")
    assert settings.llm_model == "some/model"
    assert settings.llm_model_fast == "some/model"
    assert settings.llm_model_strong == "some/model"
    assert settings.llm_model_fallback == DEFAULT_FALLBACK_MODEL
    assert settings.model_ids()["model"] == "some/model"


def test_get_settings_base_url_and_api_key_overrides(monkeypatch, tmp_path) -> None:
    settings = _settings(
        monkeypatch,
        tmp_path,
        LLM_PROVIDER="groq",
        GROQ_CLOUD_API_KEY="provider-key",
        LLM_BASE_URL="https://proxy.example.test/v1",
        LLM_API_KEY="explicit-key",
    )
    assert settings.llm_base_url == "https://proxy.example.test/v1"
    assert settings.llm_api_key is not None
    assert settings.llm_api_key.get_secret_value() == "explicit-key"


def test_get_settings_default_openrouter_key_is_used(monkeypatch, tmp_path) -> None:
    settings = _settings(monkeypatch, tmp_path, OPENROUTER_API_KEY="openrouter-key")
    assert settings.llm_provider == "openrouter"
    assert settings.api_key_configured is True
    assert settings.llm_api_key is not None
    assert settings.llm_api_key.get_secret_value() == "openrouter-key"


def test_get_settings_fallback_provider_and_model(monkeypatch, tmp_path) -> None:
    settings = _settings(
        monkeypatch,
        tmp_path,
        LLM_FALLBACK_PROVIDER="Groq",
        LLM_FALLBACK_MODEL="fallback/model",
    )
    assert settings.llm_fallback_provider == "groq"
    assert settings.llm_fallback_model == "fallback/model"
    ids = settings.model_ids()
    assert ids["fallback_provider"] == "groq"
    assert ids["fallback_model"] == "fallback/model"


def test_get_settings_fallback_provider_uses_its_default_model(monkeypatch, tmp_path) -> None:
    settings = _settings(monkeypatch, tmp_path, LLM_FALLBACK_PROVIDER="openrouter")
    assert settings.llm_fallback_provider == "openrouter"
    assert settings.llm_fallback_model == PROVIDERS["openrouter"].default_model


def test_get_settings_cloudflare_account_substitution(monkeypatch, tmp_path) -> None:
    settings = _settings(
        monkeypatch,
        tmp_path,
        LLM_PROVIDER="cloudflare",
        CLOUDFLARE_WORKERS_AI_API_KEY="cf-key",
        CLOUDFLARE_ACCOUNT_ID="account-42",
    )
    assert settings.llm_base_url == (
        "https://api.cloudflare.com/client/v4/accounts/account-42/ai/v1"
    )
    assert settings.api_key_configured is True


def test_get_settings_unknown_provider_raises(monkeypatch, tmp_path) -> None:
    with pytest.raises(ValueError, match="unknown LLM provider"):
        _settings(monkeypatch, tmp_path, LLM_PROVIDER="nope")


def test_get_settings_never_exposes_key_in_repr(monkeypatch, tmp_path) -> None:
    settings = _settings(monkeypatch, tmp_path, LLM_API_KEY="super-secret-test-key")
    assert "super-secret-test-key" not in repr(settings)
    assert settings.api_key_configured is True
