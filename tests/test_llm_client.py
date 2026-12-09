"""Unit tests for the LLM client: caching, offline mode, retries and JSON repair.

No network is used and no real API key is needed: the OpenAI-compatible
transport is faked and injected into :class:`LLMClient`.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from sciaudit.analysis.llm_client import CacheMissError, LLMClient, LLMError
from sciaudit.config import Settings

MESSAGES = [{"role": "user", "content": "hello"}]


class _StatusError(Exception):
    """Stand-in for an OpenAI APIStatusError with a given HTTP status."""

    def __init__(self, status_code: int, message: str = "synthetic provider error") -> None:
        super().__init__(message)
        self.status_code = status_code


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


def _settings() -> Settings:
    return Settings(
        llm_model_fast="fake/fast",
        llm_model_strong="fake/strong",
        llm_model_fallback="fake/fallback",
    )


def _client(
    tmp_path: Any, script: list[Any], *, offline: bool = False
) -> tuple[LLMClient, _FakeClient, list[float]]:
    fake = _FakeClient(script)
    sleeps: list[float] = []
    client = LLMClient(
        _settings(),
        cache_dir=tmp_path / "cache",
        offline=offline,
        client=fake,
        sleep_fn=sleeps.append,
    )
    return client, fake, sleeps


def test_cache_hit_avoids_second_call(tmp_path) -> None:
    first_client, first_fake, _ = _client(tmp_path, ["first answer"])
    first = first_client.complete(MESSAGES)
    assert first.content == "first answer"
    assert first.cached is False
    assert len(first_fake.completions.calls) == 1

    second_client, second_fake, _ = _client(tmp_path, [])
    second = second_client.complete(MESSAGES)
    assert second.content == "first answer"
    assert second.cached is True
    assert second_fake.completions.calls == []

    usage_lines = [
        json.loads(line)
        for line in (tmp_path / "run_usage.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [entry["cached"] for entry in usage_lines] == [False, True]
    assert all(entry["ok"] for entry in usage_lines)
    assert usage_lines[0]["usage"]["total_tokens"] == 19


def test_offline_cache_miss_raises(tmp_path) -> None:
    client, fake, _ = _client(tmp_path, [], offline=True)
    with pytest.raises(CacheMissError, match="offline"):
        client.complete(MESSAGES)
    assert fake.completions.calls == []


def test_offline_serves_from_cache(tmp_path) -> None:
    _client(tmp_path, ["cached answer"])[0].complete(MESSAGES)
    offline_client, fake, _ = _client(tmp_path, [], offline=True)
    result = offline_client.complete(MESSAGES)
    assert result.cached is True
    assert result.content == "cached answer"
    assert fake.completions.calls == []


def test_json_with_code_fences_parses(tmp_path) -> None:
    client, _, _ = _client(tmp_path, ['```json\n{"claims": []}\n```'])
    data, result = client.complete_json(MESSAGES)
    assert data == {"claims": []}
    assert result.content.startswith("```json")


def test_bad_json_triggers_exactly_one_repair(tmp_path) -> None:
    client, fake, _ = _client(tmp_path, ["not json", "still not json"])
    with pytest.raises(LLMError, match="repair"):
        client.complete_json(MESSAGES)
    assert len(fake.completions.calls) == 2
    repair_messages = fake.completions.calls[1]["messages"]
    assert repair_messages[-2] == {"role": "assistant", "content": "not json"}
    assert "could not be parsed" in repair_messages[-1]["content"]


def test_repair_round_trip_can_succeed(tmp_path) -> None:
    client, fake, _ = _client(tmp_path, ["oops", '{"ok": true}'])
    data, _ = client.complete_json(MESSAGES)
    assert data == {"ok": True}
    assert len(fake.completions.calls) == 2


def test_response_format_rejected_is_retried_without_it(tmp_path) -> None:
    client, fake, sleeps = _client(
        tmp_path,
        [_StatusError(400, "response_format is not supported"), '{"a": 1}'],
    )
    data, _ = client.complete_json(MESSAGES)
    assert data == {"a": 1}
    assert "response_format" in fake.completions.calls[0]
    assert "response_format" not in fake.completions.calls[1]
    assert sleeps == []


def test_retries_then_falls_back_to_next_model(tmp_path) -> None:
    script: list[Any] = [_StatusError(429) for _ in range(3)] + ["strong answer"]
    client, fake, sleeps = _client(tmp_path, script)
    result = client.complete(MESSAGES)
    assert result.content == "strong answer"
    assert result.model_used == "fake/strong"
    assert [call["model"] for call in fake.completions.calls] == [
        "fake/fast",
        "fake/fast",
        "fake/fast",
        "fake/strong",
    ]
    assert sleeps == [2.0, 5.0, 10.0]


def test_empty_content_is_retried(tmp_path) -> None:
    client, fake, _ = _client(tmp_path, ["   ", "real answer"])
    result = client.complete(MESSAGES)
    assert result.content == "real answer"
    assert len(fake.completions.calls) == 2


def test_auth_error_is_fatal(tmp_path) -> None:
    client, fake, _ = _client(tmp_path, [_StatusError(401, "invalid key")])
    with pytest.raises(LLMError, match="401"):
        client.complete(MESSAGES)
    assert len(fake.completions.calls) == 1
