import json

import httpx
import pytest
from typer.testing import CliRunner

from faultline import cli, llm
from faultline.config import Settings, config_path, as_toml, write_private
from faultline.core import Failure
from faultline.llm import InferenceError, OpenAICompatible

SETTINGS = Settings(
    provider="openai-compatible",
    endpoint="https://inference.example/v1/chat/completions",
    model="example-model",
    timeout=2.0,
    history_limit=0,
)
DIAGNOSIS = dict(
    error_type="File error",
    summary="The required path is missing.",
    root_cause="The file is not available at the supplied path.",
    solution="Check the path.",
    why="The command needs access to that file.",
    confidence="medium",
)


def completion(content):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


@pytest.mark.parametrize("fenced", [True, False])
def test_parse_completion_and_auth(monkeypatch, fenced):
    monkeypatch.setenv("FAULTLINE_TEST_API_KEY", "dummy-bearer")
    settings = SETTINGS.model_copy(update={"api_key_env": "FAULTLINE_TEST_API_KEY"})

    def inference(request):
        assert request.method == "POST"
        assert str(request.url) == SETTINGS.endpoint
        assert request.headers["Authorization"] == "Bearer dummy-bearer"
        payload = json.loads(request.content)
        assert payload["model"] == SETTINGS.model
        assert json.loads(payload["messages"][1]["content"])["status"] == 23
        content = json.dumps(DIAGNOSIS)
        return completion(f"```json\n{content}\n```" if fenced else content)

    provider = OpenAICompatible(settings, httpx.MockTransport(inference))
    assert provider.diagnose(Failure("false", 23)).summary == DIAGNOSIS["summary"]


@pytest.mark.parametrize(("status", "message"), [
    (429, "rate limit"), (503, "HTTP 503"), (401, "authentication"), (307, "HTTP 307"),
])
def test_api_errors(status, message):
    def inference(_request):
        return httpx.Response(status, headers={"Location": "https://other.example"}, text="secret body")

    with pytest.raises(InferenceError, match=message) as error:
        OpenAICompatible(SETTINGS, httpx.MockTransport(inference)).diagnose(Failure())
    assert "secret body" not in str(error.value)


def test_timeout():
    def inference(request):
        assert request.extensions["timeout"]["read"] == 2
        raise httpx.ReadTimeout("sensitive transport details", request=request)

    with pytest.raises(InferenceError, match="timed out"):
        OpenAICompatible(SETTINGS, httpx.MockTransport(inference)).diagnose(Failure())


def test_stream_progress_before_completion():
    progress = []
    summary = "The café invoice is missing."
    document = json.dumps({**DIAGNOSIS, "summary": summary}, ensure_ascii=False)

    class Chunks(httpx.SyncByteStream):
        def __iter__(self):
            start = json.dumps({"choices": [{"delta": {"content": document[:70]}}]}, ensure_ascii=False).encode()
            end = json.dumps({"choices": [{"delta": {"content": document[70:]}}]}, ensure_ascii=False).encode()
            first = b": ping\r\n\r\ndata: " + start + b"\r\n\r\n"
            for offset in range(0, len(first), 3):
                yield first[offset:offset + 3]
            assert progress == ["started"]
            yield b'data: {"choices":[]}\n\ndata: ' + end + b"\n\ndata: [DONE]\n\n"

    transport = httpx.MockTransport(lambda _: httpx.Response(
        200, headers={"Content-Type": "text/event-stream; charset=utf-8"}, stream=Chunks(),
    ))
    result = OpenAICompatible(SETTINGS, transport).diagnose(Failure(), on_stream=lambda: progress.append("started"))
    assert result.summary == summary
    assert progress == ["started"]


@pytest.mark.parametrize(("body", "message"), [
    (b"data: {broken}\n\n", "invalid streaming event"),
    (b'data: {"error":{"message":"sensitive error body"}}\n\n', "reported an error"),
    (b'data: {"choices":[{"delta":{"content":"{\\"error_type\\":"}}]}\n\n', "ended before completing"),
    (b'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n', "stopped before completing"),
    (b"data: " + b"X" * (1024 * 1024), "response exceeded"),
])
def test_invalid_stream(body, message):
    transport = httpx.MockTransport(lambda _: httpx.Response(
        200, headers={"Content-Type": "text/event-stream"}, content=body,
    ))
    with pytest.raises(InferenceError, match=message) as error:
        OpenAICompatible(SETTINGS, transport).diagnose(Failure())
    assert "sensitive error body" not in str(error.value)


@pytest.mark.parametrize("content", [None, "invalid JSON", "{}", json.dumps({**DIAGNOSIS, "confidence": "verified"})])
def test_invalid_completion(content):
    transport = httpx.MockTransport(lambda _: completion(content))
    with pytest.raises(InferenceError, match="malformed diagnosis"):
        OpenAICompatible(SETTINGS, transport).diagnose(Failure())


@pytest.mark.parametrize(("options", "automatic", "expected"), [
    ([], False, False),
    (["--local"], True, False),
    (["--cloud"], False, True),
    ([], True, True),
])
def test_cli_consent_and_redaction(monkeypatch, tmp_path, options, automatic, expected):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    write_private(config_path(), as_toml(SETTINGS.model_copy(update={"auto_cloud": automatic})))
    requests = []

    def inference(request):
        requests.append(request)
        return completion(json.dumps(DIAGNOSIS))

    monkeypatch.setattr(llm, "OpenAICompatible", lambda settings: OpenAICompatible(
        settings, httpx.MockTransport(inference)
    ))
    result = CliRunner().invoke(cli.app, ["diagnose", *options, "password=private-password"])
    assert result.exit_code == 0
    assert bool(requests) is expected
    if requests:
        assert "private-password" not in requests[0].content.decode()
        assert "[REDACTED]" in requests[0].content.decode()
        assert "Cloud LLM" in result.output


def test_api_failure_falls_back_to_local(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    write_private(config_path(), as_toml(SETTINGS))
    monkeypatch.setattr(llm, "OpenAICompatible", lambda settings: OpenAICompatible(
        settings, httpx.MockTransport(lambda _: httpx.Response(503))
    ))
    result = CliRunner().invoke(cli.app, ["diagnose", "--cloud", "FileNotFoundError: example"])
    assert result.exit_code == 0
    assert "HTTP 503" in result.output
    assert "Local rules" in result.output
