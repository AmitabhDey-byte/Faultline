import asyncio
import json
import sys

import httpx
import pytest
from textual.widgets import Button, ContentSwitcher, Input, TextArea
from typer.testing import CliRunner

from faultline import llm, tui
from faultline.cli import app as cli_app
from faultline.config import Settings, config_path, load_settings
from faultline.llm import OpenAICompatible
from faultline.storage import recent


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)


async def wait_for_diagnosis(app, pilot):
    result = app.query_one("#result")
    async with asyncio.timeout(10):
        while app.busy or not result.display:
            await pilot.pause(0.025)


@pytest.mark.parametrize("size", [(90, 28), (52, 22)])
def test_launcher_navigation_offline_diagnosis_and_coffee(monkeypatch, size):
    opened = []
    monkeypatch.setattr(tui.webbrowser, "open", lambda url: opened.append(url) or True)

    async def flow():
        app = tui.FaultlineApp(Settings())
        async with app.run_test(size=size) as pilot:
            assert app.query_one("#editor", TextArea).has_focus
            assert app.screen.has_class("compact") == (size[0] < 76)
            await pilot.press("q")
            assert app.query_one("#editor", TextArea).text == "q"
            await pilot.press("f1")
            assert app.query_one(ContentSwitcher).current == "help"
            if size[0] < 76:
                assert await pilot.click("#compact-menu")
                assert app.query_one("#nav-help").has_focus
            await pilot.press("ctrl+g", "right", "enter")
            assert app.query_one(ContentSwitcher).current == "support"
            assert app.query_one("#open-coffee").has_focus
            assert opened == []
            await pilot.press("enter")
            assert opened == [tui.COFFEE_URL]
            await pilot.press("f2")
            app.query_one("#editor", TextArea).text = "FileNotFoundError: sample.txt"
            await pilot.click("#analyze")
            await wait_for_diagnosis(app, pilot)
            assert app.query_one("#result").display
            assert recent(5)[0][-1] == "A required path could not be found."

    asyncio.run(flow())


@pytest.mark.parametrize("size", [(156, 41), (42, 16)])
def test_provider_grid_and_ollama_detection(monkeypatch, size):
    checked = []

    def detect(endpoint):
        checked.append(endpoint)
        return "qwen3.5:4b"

    monkeypatch.setattr(tui, "installed_model", detect)

    async def flow():
        app = tui.FaultlineApp(Settings())
        async with app.run_test(size=size) as pilot:
            await pilot.press("f3")
            grid = app.query_one("#provider")
            buttons = list(grid.query(Button))
            assert len(buttons) == 8
            assert all(button.region.height > 0 and button.region.bottom <= grid.region.bottom for button in buttons)
            assert len({(button.region.x, button.region.y) for button in buttons}) == len(buttons)

            app.query_one("#provider-offline").focus()
            await pilot.press("enter")
            assert not app.query_one("#api-key", Input).display
            app.query_one("#detect-ollama").focus()
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert checked == [Settings().offline_endpoint]
            assert app.query_one("#model", Input).value == "qwen3.5:4b"

            app.query_one("#save-api").focus()
            await pilot.press("enter", "f2")
            assert load_settings().provider == "offline"
            assert "Ollama" in str(app.query_one("#diagnose-provider").render())
            assert app.query_one("#local-rules").display

            await pilot.press("f3")
            app.query_one("#provider-hosted").focus()
            await pilot.press("enter")
            assert not app.query_one("#model", Input).display
            app.query_one("#save-api").focus()
            await pilot.press("enter", "f2")
            assert load_settings().provider == "hosted"
            assert "Faultline Hosted" in str(app.query_one("#diagnose-provider").render())
            assert app.query_one("#local-rules").display

            await pilot.press("f3")
            app.query_one("#provider-openai-compatible").focus()
            await pilot.press("enter")
            app.query_one("#endpoint", Input).value = "https://models.example.invalid/v1/chat/completions"
            app.query_one("#model", Input).value = "custom-model"
            app.query_one("#key-env", Input).value = "CUSTOM_API_KEY"
            assert not app.query_one("#api-key", Input).display
            app.query_one("#save-api").focus()
            await pilot.press("enter")
            settings = load_settings()
            assert settings.provider == "openai-compatible"
            assert settings.api_key_env == "CUSTOM_API_KEY"

    asyncio.run(flow())


def test_api_setup_preview_cancel_and_send(monkeypatch):
    requests = []
    secret = "test-session-secret-170"
    model_result = {
        "error_type": "Demo error",
        "summary": f"An example with {secret}.",
        "root_cause": "Something failed.",
        "solution": "Review the error.",
        "why": "The error explains the failure.",
        "confidence": "low",
    }

    def inference(request):
        requests.append(request)
        assert request.headers["Authorization"] == f"Bearer {secret}"
        messages = json.loads(request.content)["messages"]
        context = json.loads(messages[1]["content"])
        assert "[REDACTED REMOTE URL]" in context["stderr"]
        assert context["git"]["remote_access"] == "authentication_failed"
        assert secret not in messages[1]["content"]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(model_result)}}]})

    monkeypatch.setattr(llm, "OpenAICompatible", lambda settings: OpenAICompatible(
        settings, httpx.MockTransport(inference)
    ))

    async def flow():
        app = tui.FaultlineApp(Settings())
        async with app.run_test(size=(86, 26)) as pilot:
            await pilot.press("f3")
            model = app.query_one("#model", Input)
            assert model.disabled
            for keys, expected in (
                (("right", "right", "enter"), "grok-4.3"),
                (("f3", "left", "enter"), "gpt-6-luna"),
                (("f3", "left", "enter"), "gemini-3.5-flash-lite"),
            ):
                await pilot.press(*keys)
                assert model.value == expected
            app.query_one("#model", Input).value = "demo-model"
            key = app.query_one("#api-key", Input)
            assert key.password
            key.value = secret
            key.focus()
            await pilot.press("tab")
            assert app.query_one("#save-api").has_focus
            await pilot.press("enter")
            assert key.value == ""
            assert secret not in config_path().read_text(encoding="utf-8")
            settings = load_settings()
            assert (settings.provider, settings.model, settings.auto_cloud) == ("gemini", "demo-model", False)
            await pilot.press("f2")
            app.query_one("#editor", TextArea).text = (
                f"fatal: Authentication failed for 'https://git:{secret}@example.invalid/repo'"
            )
            assert "Gemini" in str(app.query_one("#diagnose-provider").render())
            app.query_one("#editor").focus()
            await pilot.press("tab")
            assert app.query_one("#analyze").has_focus
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert isinstance(app.screen, tui.RequestReview)
            assert secret not in app.screen.preview.plain
            assert "Git context" in app.screen.preview.plain
            assert app.screen.query_one("#cancel").has_focus
            await pilot.press("escape")
            assert requests == []
            await pilot.press("f2", "tab", "tab")
            assert app.query_one("#local-rules").has_focus
            await pilot.press("enter")
            await wait_for_diagnosis(app, pilot)
            assert requests == []
            assert "Local rules" in str(app.query_one("#result").render())
            await pilot.press("f2", "tab", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert isinstance(app.screen, tui.RequestReview)
            await pilot.press("tab")
            assert app.screen.query_one("#send").has_focus
            await pilot.press("enter")
            await wait_for_diagnosis(app, pilot)
            assert len(requests) == 1
            assert recent(5)[0][-1] == "An example with [REDACTED]."

    asyncio.run(flow())

    if sys.platform.startswith("linux"):
        key_path = config_path().with_name("gemini.key")
        assert key_path.stat().st_mode & 0o777 == 0o600
        response = CliRunner().invoke(cli_app, [
            "diagnose", "--cloud", f"fatal: Authentication failed for 'https://git:{secret}@example.invalid/repo'",
        ])
        assert response.exit_code == 0, response.output
        assert "Provider: Gemini" in response.output
        assert secret not in response.output
        assert len(requests) == 2


def test_primary_diagnosis_points_to_the_active_provider_key():
    async def flow():
        app = tui.FaultlineApp(Settings(provider="gemini", model="example-model"))
        async with app.run_test(size=(90, 28)) as pilot:
            await pilot.press("f3", "right", "enter")
            assert app.draft_provider == "openai"
            await pilot.press("f2")
            app.query_one("#editor", TextArea).text = "FileNotFoundError: sample.txt"
            await pilot.press("tab", "enter")
            assert app.query_one(ContentSwitcher).current == "api"
            assert app.draft_provider == "gemini"
            assert app.query_one("#api-key").has_focus
            assert "GEMINI_API_KEY" in str(app.query_one("#api-message").render())

    asyncio.run(flow())
