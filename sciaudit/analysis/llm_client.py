"""OpenAI-compatible LLM access with retries, fallback and disk caching.

Providers expose an OpenAI-compatible chat completions API, so the standard
``openai`` SDK is used against :attr:`Settings.llm_base_url` (primary provider)
or the base URL from :mod:`sciaudit.analysis.providers` (fallback providers).
Calls walk the configured target chain (fast -> strong -> fallback, then the
optional fallback provider), retry provider errors with exponential backoff or
a bounded ``Retry-After`` wait, and persist successful answers under
``{cache_dir}/llm/{sha256}.json`` so reruns are free and ``offline=True`` runs
never touch the network.

Every call (network or cache hit) appends one JSON line to
``{cache_dir}/../run_usage.jsonl``. API keys are only ever handed to the SDK
client; they are never logged, cached or included in an error message.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from openai import APIConnectionError, APITimeoutError, BadRequestError, OpenAI

from sciaudit.analysis.providers import (
    DEFAULT_PROVIDER,
    get_provider,
    resolve_api_key,
    resolve_base_url,
)
from sciaudit.config import Settings, get_settings

DEFAULT_TIMEOUT_SECONDS = 120.0
MAX_ATTEMPTS_PER_MODEL = 3
BACKOFF_SECONDS: tuple[float, ...] = (2.0, 5.0, 10.0, 30.0)
MAX_BACKOFF_SECONDS = 30.0
#: A ``Retry-After``/reset hint longer than this is not worth waiting for:
#: the next target in the chain gets a chance immediately instead.
MAX_RETRY_AFTER_SECONDS = 60.0
_RETRIABLE_STATUS_CODES = {408, 409, 429, 500, 502, 503, 504}
_FATAL_STATUS_CODES = {401, 403}
_FENCED_BLOCK_RE = re.compile(r"```(?:json|JSON)?[ \t]*\r?\n?(.*?)```", re.DOTALL)
_RATE_LIMIT_DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_RATE_LIMIT_RESET_HEADERS = ("x-ratelimit-reset-requests", "x-ratelimit-reset-tokens")
_DURATION_UNIT_SECONDS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}


class LLMError(RuntimeError):
    """Raised when no model produced a usable answer (or JSON could not be parsed)."""


class CacheMissError(LLMError):
    """Raised in offline mode when the requested answer is not in the disk cache."""


class _EmptyContentError(Exception):
    """Internal marker for a provider response without any text content."""


class _TargetUnavailableError(Exception):
    """Internal marker for a target that cannot be attempted (missing key/URL)."""


@dataclass(frozen=True)
class ModelTarget:
    """One ``(provider, model)`` pair in the fallback chain."""

    provider: str
    model: str


@dataclass(frozen=True)
class LLMResult:
    """Outcome of one :meth:`LLMClient.complete` call."""

    content: str
    model_requested: str
    model_used: str
    usage: dict[str, int] = field(default_factory=dict)
    latency_ms: float = 0.0
    cached: bool = False
    provider: str = ""
    estimated_cost_usd: float = 0.0
    #: True when the provider rejected ``response_format`` and the answer came
    #: from the automatic retry without it (see ``LLMClient.complete``).
    response_format_dropped: bool = False


def _dedupe_targets(targets: Sequence[ModelTarget]) -> list[ModelTarget]:
    seen: set[tuple[str, str]] = set()
    result: list[ModelTarget] = []
    for target in targets:
        key = (target.provider, target.model)
        if target.model and key not in seen:
            seen.add(key)
            result.append(target)
    return result


def _target_label(target: ModelTarget) -> str:
    """Human-readable target name; the legacy provider keeps bare model names."""
    if target.provider == DEFAULT_PROVIDER:
        return target.model
    return f"{target.provider}/{target.model}"


def _status_code(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    return status if isinstance(status, int) else None


def _describe_error(exc: BaseException) -> str:
    """Short, key-free description of an exception for logs and messages."""
    name = type(exc).__name__
    status = _status_code(exc)
    text = " ".join(str(exc).split())
    if len(text) > 300:
        text = text[:300] + "…"
    prefix = f"{name} (status {status})" if status is not None else name
    return f"{prefix}: {text}" if text else prefix


def _is_retriable(exc: BaseException) -> bool:
    if isinstance(exc, _EmptyContentError):
        return True
    if isinstance(exc, (APITimeoutError, APIConnectionError, TimeoutError, ConnectionError)):
        return True
    return _status_code(exc) in _RETRIABLE_STATUS_CODES


def _is_bad_request(exc: BaseException) -> bool:
    return isinstance(exc, BadRequestError) or _status_code(exc) == 400


def _response_headers(exc: BaseException) -> Mapping[str, Any]:
    """Response headers of an SDK error, if the exception carries them."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    return headers if headers is not None else {}


def _header(exc: BaseException, name: str) -> str | None:
    """Case-insensitive header lookup on an exception's HTTP response."""
    headers = _response_headers(exc)
    try:
        value = headers.get(name)
    except Exception:  # pragma: no cover - defensive
        return None
    if value is None:
        try:
            for key, candidate in headers.items():
                if str(key).lower() == name.lower():
                    value = candidate
                    break
        except Exception:  # pragma: no cover - defensive
            return None
    return str(value) if value is not None and str(value) else None


def _parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    """Parse a ``Retry-After`` value: delta-seconds or an HTTP-date."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return max(float(text), 0.0)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    return max((when - current).total_seconds(), 0.0)


def _parse_rate_limit_reset(value: str | None) -> float | None:
    """Parse a duration such as ``"1s"``, ``"6m0s"`` or ``"1h2m3s"`` into seconds."""
    if not value:
        return None
    matches = _RATE_LIMIT_DURATION_RE.findall(value)
    if not matches:
        return None
    return sum(float(amount) * _DURATION_UNIT_SECONDS[unit] for amount, unit in matches)


def _suggested_wait(exc: BaseException) -> float | None:
    """Provider-suggested wait before retrying, from response headers."""
    retry_after = _parse_retry_after(_header(exc, "retry-after"))
    if retry_after is not None:
        return retry_after
    waits = [
        parsed
        for name in _RATE_LIMIT_RESET_HEADERS
        if (parsed := _parse_rate_limit_reset(_header(exc, name))) is not None
    ]
    return max(waits) if waits else None


def _as_price(value: Any) -> float:
    try:
        price = float(value)
    except (TypeError, ValueError):
        return 0.0
    return price if price > 0 else 0.0


def _load_prices(env: Mapping[str, str] | None = None) -> dict[str, dict[str, float]]:
    """Read ``LLM_PRICES_JSON`` (USD per 1k tokens); malformed input means no prices."""
    raw = (env if env is not None else os.environ).get("LLM_PRICES_JSON")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    prices: dict[str, dict[str, float]] = {}
    for key, value in data.items():
        if not isinstance(value, dict):
            continue
        prices[str(key)] = {
            "input": _as_price(value.get("input")),
            "output": _as_price(value.get("output")),
        }
    return prices


def _estimate_cost(
    provider: str,
    model: str,
    usage: Mapping[str, int],
    prices: Mapping[str, Mapping[str, float]],
) -> float:
    """Estimated USD cost from token usage; 0.0 when no price is configured."""
    entry = prices.get(f"{provider}/{model}")
    if not entry:
        return 0.0
    prompt = usage.get("prompt_tokens", 0) or 0
    completion = usage.get("completion_tokens", 0) or 0
    cost = (
        prompt / 1000.0 * entry.get("input", 0.0)
        + completion / 1000.0 * entry.get("output", 0.0)
    )
    return round(cost, 6)


def _response_content(response: Any) -> str:
    choices = getattr(response, "choices", None) or []
    if not choices:
        return ""
    message = getattr(choices[0], "message", None)
    content = getattr(message, "content", None)
    return content if isinstance(content, str) else ""


def _usage_dict(response: Any) -> dict[str, int]:
    usage = getattr(response, "usage", None)
    if usage is None:
        return {}
    result: dict[str, int] = {}
    for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = getattr(usage, name, None)
        if value is None:
            continue
        try:
            result[name] = int(value)
        except (TypeError, ValueError):  # pragma: no cover - defensive
            continue
    return result


def strip_code_fences(text: str) -> str:
    """Return the JSON payload of ``text`` without Markdown code fences."""
    match = _FENCED_BLOCK_RE.search(text)
    if match:
        return match.group(1).strip()
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped[3:]
        if stripped.lower().startswith("json"):
            stripped = stripped[4:]
        if stripped.endswith("```"):
            stripped = stripped[:-3]
    return stripped.strip()


def _parse_json_object(text: str) -> dict[str, Any]:
    data = json.loads(strip_code_fences(text))
    if not isinstance(data, dict):
        raise ValueError(f"expected a JSON object, got {type(data).__name__}")
    return data


class LLMClient:
    """Chat completion client over the configured provider/model chain.

    ``client`` and ``sleep_fn`` are injection points for tests; production code
    builds one real OpenAI client per provider lazily on the first network call.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        cache_dir: str | Path = Path("output/cache"),
        offline: bool = False,
        client: Any | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        timeout: float | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.cache_dir = Path(cache_dir)
        self.offline = offline
        self._client = client
        self._clients: dict[str, Any] = {}
        self._sleep = sleep_fn or time.sleep
        self._timeout = timeout if timeout is not None else DEFAULT_TIMEOUT_SECONDS

    # ------------------------------------------------------------------ models
    def _primary_provider(self) -> str:
        return (self.settings.llm_provider or DEFAULT_PROVIDER).strip().lower()

    @property
    def target_chain(self) -> list[ModelTarget]:
        """Configured targets in priority order, deduplicated by (provider, model).

        The primary provider is paired with the legacy fast/strong models. The
        legacy fallback model is an OpenRouter router id, so it is only included
        when the primary provider is OpenRouter and no explicit fallback
        provider is configured; ``LLM_FALLBACK_PROVIDER``/``LLM_FALLBACK_MODEL``
        contribute exactly one target of their own. Nothing is discovered at
        runtime: an unset fallback adds no target.
        """
        primary = self._primary_provider()
        fallback_provider = self.settings.llm_fallback_provider
        models = [self.settings.llm_model_fast, self.settings.llm_model_strong]
        if primary == DEFAULT_PROVIDER and not fallback_provider:
            models.append(self.settings.llm_model_fallback)
        targets = [ModelTarget(primary, model) for model in models if model]
        if fallback_provider:
            provider = fallback_provider.strip().lower()
            model = self.settings.llm_fallback_model
            if not model:
                try:
                    model = get_provider(provider).default_model
                except ValueError:
                    model = None
            if model:
                targets.append(ModelTarget(provider, model))
        return _dedupe_targets(targets)

    @property
    def model_chain(self) -> list[str]:
        """The configured models, in priority order (compatibility property)."""
        return [target.model for target in self.target_chain]

    def _targets_for(self, requested: str | None) -> list[ModelTarget]:
        """Targets to attempt; a requested model belongs to the primary provider."""
        if requested is None:
            return self.target_chain
        return _dedupe_targets(
            [ModelTarget(self._primary_provider(), requested), *self.target_chain]
        )

    # ------------------------------------------------------------------- cache
    def _cache_model_key(self, target: ModelTarget) -> str:
        """Cache key fragment: unchanged for OpenRouter, provider-prefixed otherwise."""
        if target.provider == DEFAULT_PROVIDER:
            return target.model
        return f"{target.provider}/{target.model}"

    def _cache_path(self, target: ModelTarget, messages: Any, response_format: Any) -> Path:
        payload = (
            self._cache_model_key(target)
            + json.dumps(messages, sort_keys=True, ensure_ascii=False, default=str)
            + json.dumps(response_format, sort_keys=True, ensure_ascii=False)
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        return self.cache_dir / "llm" / f"{digest}.json"

    def _read_cache(self, path: Path) -> LLMResult | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or "content" not in data:
            return None
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        provider = data.get("provider")
        cost = data.get("estimated_cost_usd")
        return LLMResult(
            content=str(data["content"]),
            model_requested=str(data.get("model_requested", "")),
            model_used=str(data.get("model_used", "")),
            usage={str(key): int(value) for key, value in usage.items() if isinstance(value, int)},
            latency_ms=0.0,
            cached=True,
            # Old cache entries written before multi-provider support lack these.
            provider=provider if isinstance(provider, str) else "",
            estimated_cost_usd=float(cost) if isinstance(cost, (int, float)) else 0.0,
        )

    def _write_cache(self, path: Path, result: LLMResult) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "content": result.content,
            "model_requested": result.model_requested,
            "model_used": result.model_used,
            "usage": result.usage,
            "provider": result.provider,
            "estimated_cost_usd": result.estimated_cost_usd,
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # ------------------------------------------------------------- usage log
    def _estimate_cost(self, provider: str, model: str, usage: Mapping[str, int]) -> float:
        return _estimate_cost(provider, model, usage, _load_prices())

    def _log_usage(
        self,
        *,
        model_requested: str,
        model_used: str,
        usage: Mapping[str, int],
        latency_ms: float,
        cached: bool,
        ok: bool,
        provider: str = "",
        provider_requested: str = "",
        estimated_cost_usd: float = 0.0,
        cache: str = "none",
    ) -> None:
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "model_requested": model_requested,
            "model_used": model_used,
            "usage": dict(usage),
            "latency_ms": round(latency_ms, 1),
            "cached": cached,
            "ok": ok,
            "provider": provider,
            "provider_requested": provider_requested,
            "estimated_cost_usd": estimated_cost_usd,
            "cache": cache,
        }
        path = self.cache_dir.parent / "run_usage.jsonl"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:  # usage logging must never break a successful call
            pass

    # --------------------------------------------------------------- network
    def _client_for(self, provider: str) -> Any:
        """Lazily build (and cache) one OpenAI client per provider."""
        if provider in self._clients:
            return self._clients[provider]
        primary = self._primary_provider()
        if self._client is not None and provider == primary:
            self._clients[provider] = self._client
            return self._client
        try:
            spec = get_provider(provider)
        except ValueError as exc:
            raise _TargetUnavailableError(str(exc)) from exc
        if provider == primary:
            base_url = self.settings.llm_base_url
            api_key = (
                self.settings.llm_api_key.get_secret_value()
                if self.settings.llm_api_key is not None
                else None
            )
        else:
            try:
                base_url = resolve_base_url(spec, None, os.environ)
            except ValueError as exc:
                raise _TargetUnavailableError(str(exc)) from exc
            api_key = resolve_api_key(spec, os.getenv("LLM_API_KEY"), os.environ)
        if not api_key:
            raise _TargetUnavailableError(
                f"no API key configured for provider {provider!r} "
                f"(set {spec.api_key_env} or LLM_API_KEY)"
            )
        client = OpenAI(base_url=base_url, api_key=api_key, timeout=self._timeout)
        self._clients[provider] = client
        return client

    def _call_once(
        self,
        target: ModelTarget,
        messages: list[dict[str, Any]],
        response_format: Any,
        max_tokens: int | None,
        temperature: float | None,
    ) -> tuple[str, str, dict[str, int], float]:
        client = self._client_for(target.provider)
        kwargs: dict[str, Any] = {"model": target.model, "messages": messages}
        if response_format is not None:
            kwargs["response_format"] = response_format
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if temperature is not None:
            kwargs["temperature"] = temperature

        started = time.monotonic()
        response = client.chat.completions.create(**kwargs)
        latency_ms = (time.monotonic() - started) * 1000.0

        content = _response_content(response)
        if not content.strip():
            raise _EmptyContentError("provider returned empty content")
        model_used = getattr(response, "model", None) or target.model
        return content, str(model_used), _usage_dict(response), latency_ms

    # ---------------------------------------------------------------- public
    def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        model: str | None = None,
        response_format: Any | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> LLMResult:
        """Chat completion with retry/fallback, caching and usage logging."""
        message_list = [dict(message) for message in messages]
        primary = self._primary_provider()
        model_requested = model or (self.model_chain[0] if self.model_chain else "")
        if not model_requested:
            raise LLMError("no model configured")

        requested_target = ModelTarget(primary, model_requested)
        cache_path = self._cache_path(requested_target, message_list, response_format)
        if cache_path.exists():
            cached = self._read_cache(cache_path)
            if cached is not None:
                provider = cached.provider or primary
                estimated = self._estimate_cost(
                    provider, cached.model_used or model_requested, cached.usage
                )
                result = replace(cached, provider=provider, estimated_cost_usd=estimated)
                self._log_usage(
                    model_requested=model_requested,
                    model_used=result.model_used or model_requested,
                    usage=result.usage,
                    latency_ms=0.0,
                    cached=True,
                    ok=True,
                    provider=provider,
                    provider_requested=primary,
                    estimated_cost_usd=estimated,
                    cache="hit",
                )
                return result

        if self.offline:
            raise CacheMissError(
                f"offline mode: no cached LLM response for model {model_requested!r} "
                f"(cache key {cache_path.stem[:12]}…)"
            )

        failures = 0
        last_error = "no attempt made"
        attempted: list[str] = []
        targets = self._targets_for(model)
        last_provider = primary

        for index, target in enumerate(targets):
            last_provider = target.provider
            label = _target_label(target)
            attempted.append(label)
            model_format = response_format
            format_dropped = False
            attempt = 0
            retried_rate_limit = False
            while attempt < MAX_ATTEMPTS_PER_MODEL:
                attempt += 1
                try:
                    content, model_used, usage, latency_ms = self._call_once(
                        target, message_list, model_format, max_tokens, temperature
                    )
                except _TargetUnavailableError as exc:
                    # Missing key or unresolvable URL: skip this target, keep the chain.
                    last_error = f"{label}: {exc}"
                    break
                except Exception as exc:  # classified below
                    if _is_bad_request(exc) and model_format is not None:
                        # The provider rejected response_format: retry the same
                        # model once without it (this is not a model failure).
                        model_format = None
                        format_dropped = True
                        attempt -= 1
                        last_error = (
                            f"{label}: {_describe_error(exc)} (retried without response_format)"
                        )
                        continue
                    last_error = f"{label}: {_describe_error(exc)}"
                    if not _is_retriable(exc):
                        if _status_code(exc) in _FATAL_STATUS_CODES:
                            self._log_usage(
                                model_requested=model_requested,
                                model_used=target.model,
                                usage={},
                                latency_ms=0.0,
                                cached=False,
                                ok=False,
                                provider=target.provider,
                                provider_requested=primary,
                            )
                            raise LLMError(f"LLM request failed: {last_error}") from exc
                        # Model-level problem (bad request, unknown model, ...):
                        # give the next model in the chain a chance.
                        break
                    wait = _suggested_wait(exc) if _status_code(exc) == 429 else None
                    if wait is not None:
                        # 429 with a provider hint: at most one short wait per
                        # target; a long wait means switching targets instead.
                        if wait <= MAX_RETRY_AFTER_SECONDS and not retried_rate_limit:
                            retried_rate_limit = True
                            self._sleep(wait)
                            continue
                        break
                    has_next_attempt = attempt < MAX_ATTEMPTS_PER_MODEL
                    has_next_target = index < len(targets) - 1
                    if has_next_attempt or has_next_target:
                        delay = BACKOFF_SECONDS[min(failures, len(BACKOFF_SECONDS) - 1)]
                        delay = min(delay, MAX_BACKOFF_SECONDS)
                        failures += 1
                        self._sleep(delay)
                    continue
                else:
                    estimated = self._estimate_cost(target.provider, model_used, usage)
                    result = LLMResult(
                        content=content,
                        model_requested=model_requested,
                        model_used=model_used,
                        usage=usage,
                        latency_ms=latency_ms,
                        cached=False,
                        provider=target.provider,
                        estimated_cost_usd=estimated,
                        response_format_dropped=format_dropped,
                    )
                    self._write_cache(cache_path, result)
                    self._log_usage(
                        model_requested=model_requested,
                        model_used=model_used,
                        usage=usage,
                        latency_ms=latency_ms,
                        cached=False,
                        ok=True,
                        provider=target.provider,
                        provider_requested=primary,
                        estimated_cost_usd=estimated,
                        cache="miss",
                    )
                    return result

        self._log_usage(
            model_requested=model_requested,
            model_used=attempted[-1] if attempted else model_requested,
            usage={},
            latency_ms=0.0,
            cached=False,
            ok=False,
            provider=last_provider,
            provider_requested=primary,
        )
        raise LLMError(
            f"all models failed ({', '.join(attempted)}); last error: {last_error}"
        )

    def complete_json(
        self,
        messages: Sequence[Mapping[str, Any]],
        model: str | None = None,
        response_format: Any | None = None,
        **kwargs: Any,
    ) -> tuple[dict[str, Any], LLMResult]:
        """Like :meth:`complete`, but parse the answer as a JSON object.

        One repair round-trip is attempted with the raw output and the parse
        error; if that also fails, :class:`LLMError` carries the raw output.
        """
        fmt = response_format if response_format is not None else {"type": "json_object"}
        result = self.complete(messages, model=model, response_format=fmt, **kwargs)
        try:
            return _parse_json_object(result.content), result
        except ValueError as exc:
            repair_messages = [
                *[dict(message) for message in messages],
                {"role": "assistant", "content": result.content},
                {
                    "role": "user",
                    "content": (
                        f"Your previous reply could not be parsed as JSON: {exc}. "
                        "Reply again with ONLY the corrected JSON object, no prose and no code fences."
                    ),
                },
            ]
            repaired = self.complete(repair_messages, model=model, response_format=fmt, **kwargs)
            try:
                return _parse_json_object(repaired.content), repaired
            except ValueError as exc2:
                raw = repaired.content
                if len(raw) > 2000:
                    raw = raw[:2000] + "…"
                raise LLMError(
                    f"could not parse JSON after one repair attempt: {exc2}; raw output: {raw}"
                ) from exc2


__all__ = [
    "BACKOFF_SECONDS",
    "CacheMissError",
    "DEFAULT_TIMEOUT_SECONDS",
    "LLMClient",
    "LLMError",
    "LLMResult",
    "MAX_ATTEMPTS_PER_MODEL",
    "MAX_RETRY_AFTER_SECONDS",
    "ModelTarget",
    "strip_code_fences",
]
