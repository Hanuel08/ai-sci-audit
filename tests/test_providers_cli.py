"""CLI tests for ``sciaudit providers``.

The listing test is fully offline and asserts that no API key value can ever
appear in the output. ``--check`` is network-bound; only a mocked smoke test of
the command wiring is done here (no real request is made).
"""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

import sciaudit.cli as cli_module
from sciaudit.analysis.llm_client import LLMResult
from sciaudit.analysis.providers import available_providers
from sciaudit.cli import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def no_real_env_file(monkeypatch) -> None:
    """Never load the developer's .env into these tests (offline, deterministic)."""
    monkeypatch.setattr(cli_module, "load_env", lambda *args, **kwargs: None)


def test_providers_listing_prints_all_providers_and_never_the_key(monkeypatch, tmp_path) -> None:
    secret = "sk-test-sentinel-secret-value"
    monkeypatch.setenv("OPENROUTER_API_KEY", secret)
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["providers"])
    assert result.exit_code == 0, result.output
    for name in available_providers():
        assert name in result.output
    assert secret not in result.output
    # A missing required variable is reported by name, never as a key value.
    assert "<missing: CLOUDFLARE_ACCOUNT_ID>" in result.output
    assert "recursive/flint-v1.1:free" in result.output


def test_providers_listing_can_be_filtered(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("GROQ_CLOUD_API_KEY", "sentinel-groq-key")
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["providers", "--provider", "groq"])
    assert result.exit_code == 0, result.output
    assert "groq" in result.output
    assert "openrouter" not in result.output
    assert "sentinel-groq-key" not in result.output


class _FakeLLMClient:
    """Stand-in for LLMClient: records calls, returns canned results."""

    calls: list[dict] = []

    def __init__(self, settings, cache_dir, timeout=None) -> None:
        self.settings = settings
        self.cache_dir = cache_dir
        self.timeout = timeout

    def complete(
        self,
        messages,
        model=None,
        response_format=None,
        max_tokens=None,
        temperature=None,
    ) -> LLMResult:
        type(self).calls.append(
            {"response_format": response_format, "max_tokens": max_tokens}
        )
        content = '{"ok": true}' if response_format is not None else "OK"
        return LLMResult(
            content=content,
            model_requested=model or "test/model",
            model_used="test/model",
            latency_ms=1.0,
            provider="groq",
        )


def test_providers_check_smoke_is_mocked(monkeypatch, tmp_path) -> None:
    secret = "sentinel-groq-key"
    monkeypatch.setenv("GROQ_CLOUD_API_KEY", secret)
    monkeypatch.setattr(cli_module, "LLMClient", _FakeLLMClient)
    _FakeLLMClient.calls = []
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        app, ["providers", "--check", "--provider", "groq", "--model", "test/model"]
    )
    assert result.exit_code == 0, result.output
    assert "text: OK" in result.output
    assert "json: OK" in result.output
    assert secret not in result.output
    # One text call and one JSON call, both with a 256-token budget.
    assert [call["max_tokens"] for call in _FakeLLMClient.calls] == [256, 256]
    assert [call["response_format"] for call in _FakeLLMClient.calls] == [
        None,
        {"type": "json_object"},
    ]
