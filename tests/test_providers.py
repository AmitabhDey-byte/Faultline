import json

import httpx
import pytest
from typer.testing import CliRunner

from faultline import cli, llm
from faultline.config import ConfigError, Settings, as_toml, config_path, load_settings, set_setting, write_private
from faultline.llm import OpenAICompatible

DIAGNOSIS = {
    "error_type": "Path error",
    "summary": "The path is missing.",
    "root_cause": "The requested file was unavailable.",
    "solution": "Check the path on disk.",
    "why": "The tool needs to be able to locate its input.",
    "confidence": "medium",
}


@pytest.mark.parametrize(("provider", "url", "key", "limit_key", "model", "effort"), [
    ("gemini", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
     "GEMINI_API_KEY", "max_completion_tokens", "gemini-3.5-flash-lite", None),
    ("openai", "https://api.openai.com/v1/chat/completions", "OPENAI_API_KEY",
     "max_completion_tokens", "gpt-6-luna", "low"),
    ("grok", "https://api.x.ai/v1/chat/completions", "XAI_API_KEY",
     "max_completion_tokens", "grok-4.3", "none"),
    ("offline", "http://127.0.0.1:11434/v1/chat/completions", None, "max_tokens", "test-model", None),
])
def test_provider_routes_consent_and_redaction(monkeypatch, tmp_path, provider, url, key, limit_key, model, effort):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    if key:
        monkeypatch.setenv(key, "fake-provider-key")
    settings = Settings(provider=provider, model=model, history_limit=0,
                        endpoint="https://other.example/v1/chat/completions", api_key_env="UNRELATED_API_KEY")
    write_private(config_path(), as_toml(settings))
    calls = []

    def inference(request):
        calls.append(request)
        assert str(request.url) == url
        assert request.headers.get("Authorization") == ("Bearer fake-provider-key" if key else None)
        payload = json.loads(request.content)
        assert limit_key in payload
        assert payload["model"] == model
        assert payload.get("stream", False) is bool(key)
        assert payload.get("reasoning_effort") == effort
        assert "do-not-send" not in payload["messages"][1]["content"]
        diagnosis = json.dumps(DIAGNOSIS)
        if key:
            data = json.dumps({"choices": [{"delta": {"content": diagnosis}, "finish_reason": "stop"}]})
            return httpx.Response(200, text=f"data: {data}\n\n", headers={"Content-Type": "text/event-stream"})
        return httpx.Response(200, json={"choices": [{"message": {"content": diagnosis}}]})

    monkeypatch.setattr(llm, "OpenAICompatible", lambda config: OpenAICompatible(
        config, httpx.MockTransport(inference)
    ))
    args = ["diagnose", "password=do-not-send"]
    initial = CliRunner().invoke(cli.app, args)
    assert initial.exit_code == 0
    assert bool(calls) == (provider == "offline")
    run = CliRunner().invoke(cli.app, [*args, "--cloud"] if key else [*args, "--local"])
    assert run.exit_code == 0
    assert settings.target.label in run.output
    assert "The path is missing." in run.output


@pytest.mark.parametrize(("setting", "attempt"), [
    ("offline_endpoint", "https://somewhere.example/v1/chat/completions"),
    ("offline_endpoint", "http://localhost:11434/v1/chat/completions"),
    ("provider", "cloudflare"),
])
def test_provider_destinations_are_validated(tmp_path, monkeypatch, setting, attempt):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    with pytest.raises(ConfigError):
        set_setting(Settings(), setting, attempt)


def test_removed_hosted_settings_migrate_to_rules(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    write_private(config_path(), 'provider = "cloudflare"\ncloud_url = "https://old.example"\n'
                   "auto_cloud = true\nhistory_limit = 5\n")
    settings = load_settings()
    assert (settings.provider, settings.auto_cloud, settings.history_limit) == ("local", False, 5)
