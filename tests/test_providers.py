import json
import stat
import sys

import httpx
import pytest
from typer.testing import CliRunner

from faultline import cli
from faultline.cloud import Cloudflare
from faultline.config import ConfigError, Settings, as_toml, config_path, set_setting, write_private
from faultline.llm import OpenAICompatible

DIAGNOSIS = {
    "error_type": "Path error",
    "summary": "The path is missing.",
    "root_cause": "The requested file was unavailable.",
    "solution": "Check the path on disk.",
    "why": "The tool needs to be able to locate its input.",
    "confidence": "medium",
}


@pytest.mark.parametrize(("provider", "url", "key", "limit_key"), [
    ("gemini", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
     "GEMINI_API_KEY", "max_completion_tokens"),
    ("openai", "https://api.openai.com/v1/chat/completions", "OPENAI_API_KEY", "max_completion_tokens"),
    ("grok", "https://api.x.ai/v1/chat/completions", "XAI_API_KEY", "max_completion_tokens"),
    ("offline", "http://127.0.0.1:11434/v1/chat/completions", None, "max_tokens"),
])
def test_provider_routes_consent_and_redaction(monkeypatch, tmp_path, provider, url, key, limit_key):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    if key:
        monkeypatch.setenv(key, "fake-provider-key")
    settings = Settings(provider=provider, model="test-model", history_limit=0,
                        endpoint="https://other.example/v1/chat/completions", api_key_env="UNRELATED_API_KEY")
    write_private(config_path(), as_toml(settings))
    calls = []

    def inference(request):
        calls.append(request)
        assert str(request.url) == url
        assert request.headers.get("Authorization") == ("Bearer fake-provider-key" if key else None)
        payload = json.loads(request.content)
        assert limit_key in payload
        assert payload["model"] == "test-model"
        assert "do-not-send" not in payload["messages"][1]["content"]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(DIAGNOSIS)}}]})

    monkeypatch.setattr(cli, "OpenAICompatible", lambda config: OpenAICompatible(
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
    ("cloud_url", "https://external.example/path"),
    ("cloud_url", "http://external.example"),
])
def test_provider_destinations_are_validated(tmp_path, monkeypatch, setting, attempt):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    with pytest.raises(ConfigError):
        set_setting(Settings(), setting, attempt)


def test_cloud_buy_status_credits_and_consent(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    settings = Settings(provider="cloudflare", cloud_url="https://example.com", history_limit=0)
    write_private(config_path(), as_toml(settings))
    path, tokens = [], set()

    def service(request):
        tokens.add(request.headers["Authorization"])
        path.append(request.url.path)
        if request.url.path == "/v1/checkouts":
            assert not request.content
            return httpx.Response(200, json={
                "balance": 0, "amount_minor": 4999, "credits": 25, "checkout_url": "https://checkout.example/pay",
            })
        if request.url.path == "/v1/status":
            return httpx.Response(200, json={"balance": 25})
        assert json.loads(request.content)["stderr"] == "password=[REDACTED]"
        return httpx.Response(200, json=DIAGNOSIS)

    client = Cloudflare(settings, httpx.MockTransport(service))
    monkeypatch.setattr(cli, "Cloudflare", lambda _: client)
    runner = CliRunner()
    assert "Local rules" in runner.invoke(cli.app, ["diagnose", "error"]).output
    assert path == []
    buy = runner.invoke(cli.app, ["cloud", "buy"])
    assert buy.exit_code == 0, buy.output
    assert "₹49.99" in buy.output and "https://checkout.example/pay" in buy.output
    assert "flc_" not in buy.output
    assert "Available credits: 25" in runner.invoke(cli.app, ["cloud", "status"]).output
    result = runner.invoke(cli.app, ["diagnose", "--cloud", "password=actual-secret"])
    assert result.exit_code == 0 and "Paid Cloudflare" in result.output
    assert path == ["/v1/checkouts", "/v1/status", "/v1/diagnose"]
    assert len(tokens) == 1
    if sys.platform != "win32":
        assert stat.S_IMODE(client.token_file.stat().st_mode) == 0o600
    assert Cloudflare(Settings(cloud_url="https://other.example")).token_file != client.token_file
