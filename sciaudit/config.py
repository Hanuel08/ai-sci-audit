"""Runtime configuration loaded from environment variables and ``.env``.

The API key is wrapped in :class:`pydantic.SecretStr` so it can never leak
through ``repr``/logging. Nothing in this module ever prints or serializes the
key itself. ``LLM_API_KEY`` takes precedence over the selected provider's key
variable (``OPENROUTER_API_KEY`` by default).

``LLM_PROVIDER`` selects an entry from
:mod:`sciaudit.analysis.providers`; ``LLM_BASE_URL``, ``LLM_API_KEY`` and
``LLM_MODEL`` override the registry values. Setting ``LLM_MODEL`` also collapses
the legacy fast/strong models onto it so existing consumers keep working.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, SecretStr

from sciaudit.analysis.providers import (
    DEFAULT_PROVIDER,
    get_provider,
    resolve_api_key,
    resolve_base_url,
)

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_FAST_MODEL = "recursive/flint-v1.1:free"
DEFAULT_STRONG_MODEL = "nvidia/nemotron-3.5-super-vl:free"
DEFAULT_FALLBACK_MODEL = "openrouter/free"


class Settings(BaseModel):
    """LLM connection settings.

    All values are overridable through the environment; the defaults are
    free-tier OpenRouter models so the pipeline can run without a paid plan.
    """

    llm_base_url: str = DEFAULT_BASE_URL
    llm_api_key: SecretStr | None = None
    llm_model_fast: str = DEFAULT_FAST_MODEL
    llm_model_strong: str = DEFAULT_STRONG_MODEL
    llm_model_fallback: str = DEFAULT_FALLBACK_MODEL
    llm_provider: str = DEFAULT_PROVIDER
    llm_model: str | None = None
    llm_fallback_provider: str | None = None
    llm_fallback_model: str | None = None

    @property
    def api_key_configured(self) -> bool:
        """Whether an API key is available, without exposing its value."""
        return self.llm_api_key is not None and bool(self.llm_api_key.get_secret_value())

    def model_ids(self) -> dict[str, str]:
        """Model identifiers safe to log or store in a dossier.

        The legacy fast/strong/fallback keys are always present, plus the
        provider and model selection. Unset optional values are reported as
        empty strings so the mapping stays a ``dict[str, str]`` (the dossier
        schema stores string values).
        """
        return {
            "fast": self.llm_model_fast,
            "strong": self.llm_model_strong,
            "fallback": self.llm_model_fallback,
            "provider": self.llm_provider,
            "model": self.llm_model or "",
            "fallback_provider": self.llm_fallback_provider or "",
            "fallback_model": self.llm_fallback_model or "",
        }


def load_env(env_file: str | Path | None = None) -> None:
    """Load ``.env`` into the process environment without overriding it."""
    load_dotenv(dotenv_path=env_file, override=False)


def get_settings(env_file: str | Path | None = None) -> Settings:
    """Load settings from ``.env`` (if present) plus the process environment.

    Existing environment variables always win over values in ``.env``.
    """
    load_env(env_file)
    env = os.environ

    provider = get_provider(env.get("LLM_PROVIDER", DEFAULT_PROVIDER))
    explicit_model = env.get("LLM_MODEL") or None
    model = explicit_model or provider.default_model

    fallback_provider_name = env.get("LLM_FALLBACK_PROVIDER")
    fallback_provider = get_provider(fallback_provider_name) if fallback_provider_name else None
    fallback_model = env.get("LLM_FALLBACK_MODEL") or (
        fallback_provider.default_model if fallback_provider else None
    )

    api_key = resolve_api_key(provider, env.get("LLM_API_KEY"), env)

    return Settings(
        llm_base_url=resolve_base_url(provider, env.get("LLM_BASE_URL"), env),
        llm_api_key=SecretStr(api_key) if api_key else None,
        # LLM_MODEL wins over the per-tier models so existing consumers see it.
        llm_model_fast=explicit_model or env.get("LLM_MODEL_FAST", DEFAULT_FAST_MODEL),
        llm_model_strong=explicit_model or env.get("LLM_MODEL_STRONG", DEFAULT_STRONG_MODEL),
        llm_model_fallback=env.get("LLM_MODEL_FALLBACK", DEFAULT_FALLBACK_MODEL),
        llm_provider=provider.name,
        llm_model=model,
        llm_fallback_provider=fallback_provider.name if fallback_provider else None,
        llm_fallback_model=fallback_model,
    )


__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_FAST_MODEL",
    "DEFAULT_FALLBACK_MODEL",
    "DEFAULT_STRONG_MODEL",
    "Settings",
    "get_settings",
    "load_env",
]
