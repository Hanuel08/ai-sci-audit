"""Multi-provider LLM client tests: targets, fallback, 429 handling, usage log.

No network is used and no real API key is needed: ``OpenAI`` is monkeypatched
where client construction is asserted, and the OpenAI-compatible transport is
faked and injected everywhere else.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from typing import Any

import pytest

import sciaudit.analysis.llm_client as llm_client_module
from sciaudit.analysis.llm_client import (
    LLMClient,
    LLMError,
    ModelTarget,
    _estimate_cost,
    _load_prices,
    _parse_rate_limit_reset,
    _parse_retry_after,
    _suggested_wait,
)
from sciaudit.analysis.providers import PROVIDERS, available_providers, resolve_base_url
from sciaudit.config import (
    DEFAULT_FALLBACK_MODEL,
    DEFAULT_FAST_MODEL,
    DEFAULT_STRONG_MODEL,
    Settings,
    get_settings,
)

MESSAGES = [{"role": "user", "content": "hello"}]

# Every variable that could influence get_settings() or the usage log,
# including each provider's key variable. Names only - values are never read.
_ENV_VARS = {
    "LLM_PROVIDER",
    "LLM_MODEL",
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "LLM_MODEL_FAST",
    "LLM_MODEL_STRONG",
    "LLM_MODEL_FALLBACK",
    "LLM_FALLBACK_PROVIDER",
    "LLM_FALLBACK_MODEL",
    "LLM_PRICES_JSON",
    "CLOUDFLARE_ACCOUNT_ID",
} | {spec.api_key_env for spec in PROVIDERS.values()}


@pytest.fixture(autouse=True)
def clean_llm_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Remove every LLM variable so tests never see the developer's shell/.env."""
    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


# --------------------------------------------------------------------- fakes
class _StatusError(Exception):
    """Stand-in for an OpenAI APIStatusError with a given HTTP status."""

    def __init__(
        self,
        status_code: int,
        message: str = "synthetic provider error",
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        if headers is not None:
            self.response = SimpleNamespace(headers=headers)


class _FakeUsage:
    prompt_tokens = 12
    completion_tokens = 7
    total_tokens = 19


def _fake_response(content: str, model: str) -> Any:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=_FakeUsage(),
        model=model,
    )


class _FakeCompletions:
    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if not self.script:
            raise AssertionError("unexpected completion call")
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return _fake_response(str(item), str(kwargs["model"]))


class _FakeClient:
    def __init__(self, script: list[Any]) -> None:
        self.completions = _FakeCompletions(script)
        self.chat = SimpleNamespace(completions=self.completions)


class _CapturingOpenAI:
    """monkeypatched OpenAI: records constructor kwargs instead of networking."""

    instances: list["_CapturingOpenAI"] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        type(self).instances.append(self)


@pytest.fixture
def capture_openai(monkeypatch: pytest.MonkeyPatch) -> type[_CapturingOpenAI]:
    _CapturingOpenAI.instances = []
    monkeypatch.setattr(llm_client_module, "OpenAI", _CapturingOpenAI)
    return _CapturingOpenAI


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "llm_provider": "openrouter",
        "llm_base_url": PROVIDERS["openrouter"].base_url,
        "llm_model_fast": "fake/fast",
        "llm_model_strong": "fake/strong",
        "llm_model_fallback": "fake/fallback",
    }
    values.update(overrides)
    return Settings(**values)


def _client(
    tmp_path: Any, script: list[Any], *, offline: bool = False, **settings: Any
) -> tuple[LLMClient, _FakeClient, list[float]]:
    fake = _FakeClient(script)
    sleeps: list[float] = []
    client = LLMClient(
        _settings(**settings),
        cache_dir=tmp_path / "cache",
        offline=offline,
        client=fake,
        sleep_fn=sleeps.append,
    )
    return client, fake, sleeps


def _legacy_cache_path(cache_dir: Any, model: str, messages: Any, response_format: Any):
    """The cache path formula from before multi-provider support."""
    payload = (
        model
        + json.dumps(messages, sort_keys=True, ensure_ascii=False, default=str)
        + json.dumps(response_format, sort_keys=True, ensure_ascii=False)
    )
    return cache_dir / "llm" / f"{hashlib.sha256(payload.encode('utf-8')).hexdigest()}.json"


# --------------------------------------------------------------------- models
def test_default_settings_model_chain_is_the_legacy_three(tmp_path) -> None:
    settings = get_settings(env_file=tmp_path / "does-not-exist.env")
    client = LLMClient(settings, cache_dir=tmp_path / "cache")
    assert client.model_chain == [
        DEFAULT_FAST_MODEL,
        DEFAULT_STRONG_MODEL,
        DEFAULT_FALLBACK_MODEL,
    ]
    assert client.target_chain == [
        ModelTarget("openrouter", DEFAULT_FAST_MODEL),
        ModelTarget("openrouter", DEFAULT_STRONG_MODEL),
        ModelTarget("openrouter", DEFAULT_FALLBACK_MODEL),
    ]


def test_target_chain_skips_empty_and_duplicate_models(tmp_path) -> None:
    client = LLMClient(
        _settings(
            llm_model_fast="",
            llm_model_strong="only/one",
            llm_model_fallback="only/one",
        ),
        cache_dir=tmp_path / "cache",
    )
    assert client.target_chain == [ModelTarget("openrouter", "only/one")]
    assert client.model_chain == ["only/one"]


def test_target_chain_appends_fallback_provider(tmp_path) -> None:
    client = LLMClient(
        _settings(llm_fallback_provider="groq", llm_fallback_model="llama/fallback"),
        cache_dir=tmp_path / "cache",
    )
    # An explicit fallback provider replaces the legacy OpenRouter fallback.
    assert client.target_chain == [
        ModelTarget("openrouter", "fake/fast"),
        ModelTarget("openrouter", "fake/strong"),
        ModelTarget("groq", "llama/fallback"),
    ]


def test_legacy_fallback_is_not_paired_with_another_provider(tmp_path) -> None:
    client = LLMClient(_settings(llm_provider="google"), cache_dir=tmp_path / "cache")
    assert client.target_chain == [
        ModelTarget("google", "fake/fast"),
        ModelTarget("google", "fake/strong"),
    ]


def test_model_override_on_another_provider_has_no_openrouter_fallback(
    clean_llm_env, tmp_path
) -> None:
    clean_llm_env.setenv("LLM_PROVIDER", "groq")
    clean_llm_env.setenv("LLM_MODEL", "X")
    settings = get_settings(env_file=tmp_path / "does-not-exist.env")
    client = LLMClient(settings, cache_dir=tmp_path / "cache")
    assert client.target_chain == [ModelTarget("groq", "X")]


def test_explicit_fallback_provider_is_appended_exactly(clean_llm_env, tmp_path) -> None:
    clean_llm_env.setenv("LLM_PROVIDER", "groq")
    clean_llm_env.setenv("LLM_MODEL", "X")
    clean_llm_env.setenv("LLM_FALLBACK_PROVIDER", "google")
    clean_llm_env.setenv("LLM_FALLBACK_MODEL", "Y")
    settings = get_settings(env_file=tmp_path / "does-not-exist.env")
    client = LLMClient(settings, cache_dir=tmp_path / "cache")
    assert client.target_chain == [ModelTarget("groq", "X"), ModelTarget("google", "Y")]


def test_target_chain_uses_fallback_provider_default_model(tmp_path) -> None:
    client = LLMClient(
        _settings(llm_fallback_provider="openrouter", llm_fallback_model=None),
        cache_dir=tmp_path / "cache",
    )
    assert ModelTarget("openrouter", PROVIDERS["openrouter"].default_model) in client.target_chain


def test_target_chain_dedupes_by_provider_and_model(tmp_path) -> None:
    client = LLMClient(
        _settings(llm_fallback_provider="openrouter", llm_fallback_model="fake/fast"),
        cache_dir=tmp_path / "cache",
    )
    assert client.target_chain.count(ModelTarget("openrouter", "fake/fast")) == 1


# ------------------------------------------------------------ client building
@pytest.mark.parametrize("provider_name", available_providers())
def test_primary_client_uses_provider_base_url_and_key(
    provider_name: str, clean_llm_env, tmp_path, capture_openai
) -> None:
    spec = PROVIDERS[provider_name]
    clean_llm_env.setenv("LLM_PROVIDER", provider_name)
    clean_llm_env.setenv(spec.api_key_env, f"test-key-{provider_name}")
    clean_llm_env.setenv("CLOUDFLARE_ACCOUNT_ID", "account-42")
    settings = get_settings(env_file=tmp_path / "does-not-exist.env")

    client = LLMClient(settings, cache_dir=tmp_path / "cache")
    built = client._client_for(provider_name)

    expected_url = resolve_base_url(spec, None, {"CLOUDFLARE_ACCOUNT_ID": "account-42"})
    assert built is capture_openai.instances[-1]
    assert built.kwargs["base_url"] == expected_url
    assert built.kwargs["api_key"] == f"test-key-{provider_name}"
    assert built.kwargs["timeout"] == llm_client_module.DEFAULT_TIMEOUT_SECONDS
    # The client is reused instead of rebuilt on the next call.
    assert client._client_for(provider_name) is built
    assert len(capture_openai.instances) == 1


@pytest.mark.parametrize("provider_name", available_providers())
def test_fallback_client_uses_provider_base_url_and_key(
    provider_name: str, clean_llm_env, tmp_path, capture_openai
) -> None:
    spec = PROVIDERS[provider_name]
    clean_llm_env.setenv("OPENROUTER_API_KEY", "primary-key")
    clean_llm_env.setenv(spec.api_key_env, f"test-key-{provider_name}")
    clean_llm_env.setenv("CLOUDFLARE_ACCOUNT_ID", "account-42")
    clean_llm_env.setenv("LLM_FALLBACK_PROVIDER", provider_name)
    clean_llm_env.setenv("LLM_FALLBACK_MODEL", "fallback/model")
    settings = get_settings(env_file=tmp_path / "does-not-exist.env")

    client = LLMClient(settings, cache_dir=tmp_path / "cache")
    built = client._client_for(provider_name)

    expected_url = resolve_base_url(spec, None, {"CLOUDFLARE_ACCOUNT_ID": "account-42"})
    assert built.kwargs["base_url"] == expected_url
    assert built.kwargs["api_key"] == f"test-key-{provider_name}"


def test_missing_key_skips_target_without_aborting_chain(tmp_path) -> None:
    sleeps: list[float] = []
    client = LLMClient(
        _settings(llm_fallback_provider="groq", llm_fallback_model="groq/model"),
        cache_dir=tmp_path / "cache",
        sleep_fn=sleeps.append,
    )
    fallback = _FakeClient(["fallback answer"])
    client._clients["groq"] = fallback

    result = client.complete(MESSAGES)

    assert result.content == "fallback answer"
    assert result.provider == "groq"
    assert sleeps == []  # a missing key is not retried
    entry = json.loads((tmp_path / "run_usage.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert entry["provider"] == "groq"
    assert entry["provider_requested"] == "openrouter"


# ------------------------------------------------------------------- fallback
def test_cross_provider_fallback_records_both_providers(tmp_path) -> None:
    primary = _FakeClient([_StatusError(503) for _ in range(3)])
    fallback = _FakeClient(["fallback answer"])
    sleeps: list[float] = []
    client = LLMClient(
        _settings(
            llm_model_strong="",
            llm_model_fallback="",
            llm_fallback_provider="groq",
            llm_fallback_model="groq/model",
        ),
        cache_dir=tmp_path / "cache",
        client=primary,
        sleep_fn=sleeps.append,
    )
    client._clients["groq"] = fallback

    result = client.complete(MESSAGES)

    assert result.content == "fallback answer"
    assert result.provider == "groq"
    assert result.model_used == "groq/model"
    assert [call["model"] for call in primary.completions.calls] == ["fake/fast"] * 3
    assert [call["model"] for call in fallback.completions.calls] == ["groq/model"]
    assert sleeps == [2.0, 5.0, 10.0]
    entry = json.loads((tmp_path / "run_usage.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert entry["provider"] == "groq"
    assert entry["provider_requested"] == "openrouter"
    assert entry["ok"] is True


def test_requested_model_is_assumed_to_belong_to_primary_provider(tmp_path) -> None:
    client, fake, _ = _client(tmp_path, ["answer"])
    result = client.complete(MESSAGES, model="explicit/model")
    assert result.provider == "openrouter"
    assert fake.completions.calls[0]["model"] == "explicit/model"


# --------------------------------------------------------------- rate limits
def test_429_short_retry_after_sleeps_once_then_retries(tmp_path) -> None:
    client, fake, sleeps = _client(
        tmp_path, [_StatusError(429, headers={"retry-after": "5"}), "answer"]
    )
    result = client.complete(MESSAGES)
    assert result.content == "answer"
    assert sleeps == [5.0]
    assert len(fake.completions.calls) == 2


def test_429_long_retry_after_moves_to_next_target(tmp_path) -> None:
    client, fake, sleeps = _client(
        tmp_path, [_StatusError(429, headers={"retry-after": "120"}), "strong answer"]
    )
    result = client.complete(MESSAGES)
    assert result.content == "strong answer"
    assert result.model_used == "fake/strong"
    assert sleeps == []
    assert [call["model"] for call in fake.completions.calls] == ["fake/fast", "fake/strong"]


def test_429_cannot_consume_three_attempts_per_model(tmp_path) -> None:
    client, fake, _ = _client(
        tmp_path,
        [
            _StatusError(429, headers={"retry-after": "5"}),
            _StatusError(429, headers={"retry-after": "5"}),
            "next model answer",
        ],
    )
    result = client.complete(MESSAGES)
    assert result.model_used == "fake/strong"
    assert [call["model"] for call in fake.completions.calls] == [
        "fake/fast",
        "fake/fast",
        "fake/strong",
    ]


def test_503_uses_bounded_backoff_retry(tmp_path) -> None:
    client, fake, sleeps = _client(tmp_path, [_StatusError(503), "answer"])
    result = client.complete(MESSAGES)
    assert result.content == "answer"
    assert sleeps == [2.0]
    assert len(fake.completions.calls) == 2


# ----------------------------------------------------------- header parsing
def test_parse_retry_after_seconds() -> None:
    assert _parse_retry_after("5") == 5.0
    assert _parse_retry_after("0.5") == 0.5
    assert _parse_retry_after("-3") == 0.0
    assert _parse_retry_after("not-a-date") is None
    assert _parse_retry_after(None) is None


def test_parse_retry_after_http_date() -> None:
    now = datetime(2015, 10, 21, 7, 27, 30, tzinfo=timezone.utc)
    value = format_datetime(
        datetime(2015, 10, 21, 7, 28, 0, tzinfo=timezone.utc), usegmt=True
    )
    assert _parse_retry_after(value, now=now) == 30.0
    # A date in the past never yields a negative wait.
    assert _parse_retry_after(value, now=now + timedelta(minutes=5)) == 0.0


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1s", 1.0),
        ("1m30s", 90.0),
        ("6m0s", 360.0),
        ("1h2m3s", 3723.0),
        ("500ms", 0.5),
        ("nonsense", None),
        (None, None),
    ],
)
def test_parse_rate_limit_reset(value: str | None, expected: float | None) -> None:
    assert _parse_rate_limit_reset(value) == expected


def test_suggested_wait_prefers_retry_after() -> None:
    exc = _StatusError(
        429, headers={"retry-after": "7", "x-ratelimit-reset-requests": "1m30s"}
    )
    assert _suggested_wait(exc) == 7.0


def test_suggested_wait_uses_rate_limit_reset_headers() -> None:
    exc = _StatusError(
        429,
        headers={"x-ratelimit-reset-requests": "1m30s", "x-ratelimit-reset-tokens": "6m0s"},
    )
    assert _suggested_wait(exc) == 360.0


def test_suggested_wait_absent_headers_is_none() -> None:
    assert _suggested_wait(_StatusError(429)) is None


# ---------------------------------------------------------------------- cache
def test_same_model_on_two_providers_gets_different_cache_files(tmp_path) -> None:
    client = LLMClient(_settings(), cache_dir=tmp_path)
    openrouter = client._cache_path(ModelTarget("openrouter", "shared/model"), MESSAGES, None)
    groq = client._cache_path(ModelTarget("groq", "shared/model"), MESSAGES, None)
    assert openrouter != groq


def test_openrouter_cache_key_is_unchanged(tmp_path) -> None:
    client = LLMClient(_settings(), cache_dir=tmp_path)
    path = client._cache_path(
        ModelTarget("openrouter", "fake/fast"), MESSAGES, {"type": "json_object"}
    )
    assert path == _legacy_cache_path(
        tmp_path, "fake/fast", MESSAGES, {"type": "json_object"}
    )


def test_complete_uses_the_legacy_openrouter_cache_path(tmp_path) -> None:
    client, _, _ = _client(tmp_path, ["answer"])
    client.complete(MESSAGES)
    assert _legacy_cache_path(tmp_path / "cache", "fake/fast", MESSAGES, None).exists()


def test_old_cache_entries_without_provider_still_load(tmp_path) -> None:
    _client(tmp_path, ["cached answer"])[0].complete(MESSAGES)
    path = _legacy_cache_path(tmp_path / "cache", "fake/fast", MESSAGES, None)
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("provider", None)
    data.pop("estimated_cost_usd", None)
    path.write_text(json.dumps(data), encoding="utf-8")

    offline_client, fake, _ = _client(tmp_path, [], offline=True)
    result = offline_client.complete(MESSAGES)

    assert result.cached is True
    assert result.content == "cached answer"
    assert result.provider == "openrouter"  # falls back to the requested provider
    assert result.estimated_cost_usd == 0.0
    assert fake.completions.calls == []


# ----------------------------------------------------------------------- json
def test_malformed_json_repairs_once_then_raises(tmp_path) -> None:
    client, fake, _ = _client(tmp_path, ["not json", "still not json"])
    with pytest.raises(LLMError, match="repair"):
        client.complete_json(MESSAGES)
    assert len(fake.completions.calls) == 2


# ----------------------------------------------------------------- usage log
def test_usage_log_keeps_old_fields_and_adds_provider_fields(tmp_path) -> None:
    client, _, _ = _client(tmp_path, ["answer"])
    client.complete(MESSAGES)
    entry = json.loads(
        (tmp_path / "run_usage.jsonl").read_text(encoding="utf-8").splitlines()[0]
    )
    for key in (
        "timestamp",
        "model_requested",
        "model_used",
        "usage",
        "latency_ms",
        "cached",
        "ok",
    ):
        assert key in entry
    assert entry["provider"] == "openrouter"
    assert entry["provider_requested"] == "openrouter"
    assert entry["estimated_cost_usd"] == 0.0
    assert entry["cache"] == "miss"


def test_usage_log_cache_hit_keeps_provider(tmp_path) -> None:
    _client(tmp_path, ["answer"])[0].complete(MESSAGES)
    offline_client, _, _ = _client(tmp_path, [], offline=True)
    offline_client.complete(MESSAGES)
    entry = json.loads(
        (tmp_path / "run_usage.jsonl").read_text(encoding="utf-8").splitlines()[-1]
    )
    assert entry["cached"] is True
    assert entry["cache"] == "hit"
    assert entry["provider"] == "openrouter"


def test_usage_log_cost_from_prices_env(tmp_path, clean_llm_env) -> None:
    clean_llm_env.setenv(
        "LLM_PRICES_JSON",
        json.dumps({"openrouter/fake/fast": {"input": 1.0, "output": 2.0}}),
    )
    client, _, _ = _client(tmp_path, ["answer"])
    result = client.complete(MESSAGES)
    # 12 prompt tokens * 1.0/1k + 7 completion tokens * 2.0/1k
    assert result.estimated_cost_usd == pytest.approx(0.026)
    entry = json.loads(
        (tmp_path / "run_usage.jsonl").read_text(encoding="utf-8").splitlines()[0]
    )
    assert entry["estimated_cost_usd"] == pytest.approx(0.026)


def test_load_prices_ignores_malformed_input() -> None:
    assert _load_prices({}) == {}
    assert _load_prices({"LLM_PRICES_JSON": "not json"}) == {}
    assert _load_prices({"LLM_PRICES_JSON": '["x"]'}) == {}
    assert _load_prices(
        {"LLM_PRICES_JSON": '{"p/m": {"input": "bad", "output": 2}}'}
    ) == {"p/m": {"input": 0.0, "output": 2.0}}


def test_estimate_cost_never_guesses_prices() -> None:
    usage = {"prompt_tokens": 10, "completion_tokens": 5}
    assert _estimate_cost("p", "m", usage, {}) == 0.0
    prices = {"p/m": {"input": 1.0, "output": 2.0}}
    assert _estimate_cost("p", "m", usage, prices) == pytest.approx(0.02)
