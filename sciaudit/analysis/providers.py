"""Registry of OpenAI-compatible LLM providers.

Each :class:`ProviderSpec` describes one provider: its OpenAI-compatible base
URL, the environment variable that holds its API key, and optional extras such
as a default model, JSON-mode support, extra headers or required environment
variables (for example Cloudflare's account id).

Only environment variable *names* live in this module. Key values are read at
runtime from the environment (or ``.env``) and are never stored, logged or
returned by the registry itself.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

DEFAULT_PROVIDER = "openrouter"
_ACCOUNT_ID_PLACEHOLDER = "{account_id}"
_ACCOUNT_ID_ENV = "CLOUDFLARE_ACCOUNT_ID"


@dataclass(frozen=True)
class ProviderSpec:
    """Static description of one OpenAI-compatible provider."""

    name: str
    base_url: str
    api_key_env: str
    default_model: str | None = None
    json_mode: bool = True
    extra_headers: Mapping[str, str] = field(default_factory=dict)
    requires: tuple[str, ...] = ()


PROVIDERS: dict[str, ProviderSpec] = {
    "openrouter": ProviderSpec(
        name="openrouter",
        base_url="https://openrouter.ai/api/v1",
        api_key_env="OPENROUTER_API_KEY",
        default_model="recursive/flint-v1.1:free",
    ),
    "requesty": ProviderSpec(
        name="requesty",
        base_url="https://router.requesty.ai/v1",
        api_key_env="REQUESTY_API_KEY",
    ),
    "google": ProviderSpec(
        name="google",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        api_key_env="GOOGLE_AI_STUDIO_API_KEY",
        # Verified with a real request on 2026-12-08 (see README).
        default_model="gemini-flash-latest",
    ),
    "nvidia": ProviderSpec(
        name="nvidia",
        base_url="https://integrate.api.nvidia.com/v1",
        api_key_env="NVIDIA_NIM_API_KEY",
    ),
    "groq": ProviderSpec(
        name="groq",
        base_url="https://api.groq.com/openai/v1",
        api_key_env="GROQ_CLOUD_API_KEY",
        # Verified with a real request on 2026-12-07 (see README).
        default_model="openai/gpt-oss-20b",
    ),
    "huggingface": ProviderSpec(
        name="huggingface",
        base_url="https://router.huggingface.co/v1",
        api_key_env="HUGGING_FACE_API_KEY",
    ),
    "vercel": ProviderSpec(
        name="vercel",
        base_url="https://ai-gateway.vercel.sh/v1",
        api_key_env="VERCEL_GATEWAY_API_KEY",
        # Verified with a real request on 2026-12-07 (see README).
        default_model="alibaba/qwen-3-14b",
    ),
    "mistral": ProviderSpec(
        name="mistral",
        base_url="https://api.mistral.ai/v1",
        api_key_env="MISTRAL",
    ),
    "cohere": ProviderSpec(
        name="cohere",
        base_url="https://api.cohere.ai/compatibility/v1",
        api_key_env="COHERE",
        # Verified with a real request on 2026-12-07 (see README).
        default_model="command-a-03-2025",
    ),
    "cloudflare": ProviderSpec(
        name="cloudflare",
        base_url="https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1",
        api_key_env="CLOUDFLARE_WORKERS_AI_API_KEY",
        requires=(_ACCOUNT_ID_ENV,),
    ),
}


def available_providers() -> list[str]:
    """Registered provider names, sorted for stable error messages."""
    return sorted(PROVIDERS)


def get_provider(name: str) -> ProviderSpec:
    """Look up a provider by name (case-insensitive).

    Raises:
        ValueError: if ``name`` is not registered; the message lists the
            available provider names.
    """
    key = (name or "").strip().lower()
    spec = PROVIDERS.get(key)
    if spec is None:
        available = ", ".join(available_providers())
        raise ValueError(f"unknown LLM provider {name!r}; available providers: {available}")
    return spec


def resolve_base_url(
    spec: ProviderSpec,
    override: str | None,
    env: Mapping[str, str],
) -> str:
    """Return the OpenAI-compatible base URL for ``spec``.

    ``override`` (for example ``LLM_BASE_URL``) wins over the registry entry.
    ``{account_id}`` is substituted from ``CLOUDFLARE_ACCOUNT_ID``. Every
    variable listed in :attr:`ProviderSpec.requires` must be present in
    ``env``, otherwise a :class:`ValueError` naming the missing variable is
    raised.
    """
    template = override or spec.base_url
    missing = [name for name in spec.requires if not env.get(name)]
    if missing:
        raise ValueError(
            f"provider {spec.name!r} requires environment variable(s): {', '.join(missing)}"
        )
    if _ACCOUNT_ID_PLACEHOLDER in template:
        account_id = env.get(_ACCOUNT_ID_ENV)
        if not account_id:
            raise ValueError(
                f"provider {spec.name!r} base URL contains {_ACCOUNT_ID_PLACEHOLDER}; "
                f"set {_ACCOUNT_ID_ENV}"
            )
        template = template.replace(_ACCOUNT_ID_PLACEHOLDER, account_id)
    return template


def resolve_api_key(
    spec: ProviderSpec,
    explicit: str | None,
    env: Mapping[str, str],
) -> str | None:
    """Return the API key for ``spec`` without ever logging it.

    An explicit key (for example ``LLM_API_KEY``) wins over the provider's own
    environment variable. Returns ``None`` when neither is set; a value from a
    different provider's variable is never returned.
    """
    if explicit:
        return explicit
    return env.get(spec.api_key_env) or None


__all__ = [
    "DEFAULT_PROVIDER",
    "PROVIDERS",
    "ProviderSpec",
    "available_providers",
    "get_provider",
    "resolve_api_key",
    "resolve_base_url",
]
