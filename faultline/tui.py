import os
import sqlite3
import sys
import webbrowser
from functools import partial
from subprocess import DEVNULL, Popen

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Resize
from textual.screen import ModalScreen
from textual.widgets import Button, ContentSwitcher, Footer, Input, Label, Select, Static, TextArea
from textual.worker import get_current_worker

from . import __version__, storage
from .config import API_PROVIDERS, ConfigError, Settings, configure_api, saved_api_key
from .core import Failure, diagnosis_text, preview_text
from .llm import analyze, valid_key
from .shell import external_launch

COFFEE_URL = "buymeacoffee.com/amitabh_dey"

_HELP = (
    ("Diagnose", "Paste an error to get a summary, probable cause, and suggested fix."),
    ("Use API", "Choose a Gemini, OpenAI, or Grok model. Review the request before sending terminal text."),
    ("faultline run -- COMMAND", "Run an executable and diagnose its captured output on failure."),
    ("faultline shell", "Open a Linux terminal session that captures failed commands’ output."),
    ("faultline history", "See saved diagnoses. Add --clear to delete them."),
    ("faultline --help", "See all commands and flags."),
)


class RequestReview(ModalScreen[bool]):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, preview: Text) -> None:
        super().__init__()
        self.preview = preview

    def compose(self) -> ComposeResult:
        with Vertical(id="review"):
            yield Label("Review API request", classes="section-title")
            with VerticalScroll(id="preview"):
                yield Static(self.preview)
            with Horizontal(classes="actions"):
                yield Button("Cancel", id="cancel")
                yield Button("Send request", id="send", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#cancel", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "send")

    def action_cancel(self) -> None:
        self.dismiss(False)


class FaultlineApp(App[None]):
    TITLE = "Faultline"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("f1", "view('help')", "Help"),
        Binding("f2", "view('diagnose')", "Diagnose"),
        Binding("f3", "view('api')", "Use API"),
        Binding("f4", "view('support')", "Support"),
        Binding("ctrl+q", "quit", "Quit", priority=True),
    ]
    CSS = """
    $ink: #edf4fc;
    $muted-ink: #a9b8ce;
    $canvas: #101620;
    $card: #182332;
    $outline: #51607a;
    $amber: #ffc579;
    $teal: #86e6d2;
    Screen { background: $canvas; color: $ink; align: center top; }
    #layout { width: 100%; max-width: 92; height: 1fr; padding: 0 2; }
    #identity { height: 3; border-bottom: solid $outline; }
    #brand, #indicator {
        width: 1fr; height: 2; content-align: left middle; text-overflow: ellipsis;
    }
    #indicator { color: $teal; content-align: right middle; }
    #nav { layout: grid; grid-size: 4; grid-columns: 1fr; grid-gutter: 0 1; height: 3; margin: 1 0; }
    Screen.compact #nav { grid-size: 2; height: 6; margin: 0 0 1 0; }
    Screen.compact #layout { padding: 0 1; }
    Button {
        background: $card; color: $ink; border: none; min-width: 0;
        height: 3; padding: 0 1; text-style: bold;
    }
    #nav Button { width: 100%; }
    #nav Button.selected { background: $teal; color: $canvas; }
    Button.-primary { background: $amber; color: $canvas; }
    Button:hover { tint: white 12%; }
    Button:focus { border: tall $amber; }
    Button.-active { tint: white 28%; }
    #views { height: 1fr; }
    .page { padding: 0 1 1 1; }
    .section-title { text-style: bold; color: $ink; }
    .hint { color: $muted-ink; height: auto; }
    .actions { height: 3; margin: 1 0 0 0; }
    .actions Button { width: auto; margin-right: 1; }
    #editor { height: 6; margin: 1 0 0 0; }
    Screen.compact #editor { height: 4; margin: 0; }
    Screen.compact #diagnose .hint { display: none; }
    TextArea, Input, SelectCurrent {
        background: $card; color: $ink; border: tall $outline;
    }
    TextArea:focus, Input:focus, Select:focus SelectCurrent { border: tall $teal; }
    #result { margin-top: 1; height: auto; padding: 1 2; border-left: thick $teal; background: $card; }
    #progress, #api-message, #support-message { height: auto; color: $muted-ink; margin-top: 1; }
    .error { color: #ffb3b3 !important; }
    #help-detail { margin: 1 0; height: auto; }
    #coffee-link { color: $teal; margin-top: 1; height: auto; }
    Footer { background: $card; color: $muted-ink; }
    RequestReview { align: center middle; background: $canvas 80%; }
    #review {
        background: $card; width: 90%; max-width: 78; height: 75%;
        padding: 1 2; border: round $teal;
    }
    #preview { height: 1fr; margin-top: 1; }
    """

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self.settings = settings
        self.session_key = ""
        self.draft_provider = settings.provider if settings.provider in API_PROVIDERS else "gemini"
        self.busy = False

    def compose(self) -> ComposeResult:
        with Vertical(id="layout"):
            with Horizontal(id="identity"):
                yield Static(Text.assemble(("╱ ", "bold #ffc579"), ("Faultline", "bold"), f"  {__version__}"), id="brand")
                yield Static(id="indicator", markup=False)
            with Vertical(id="nav"):
                yield Button("Diagnose", id="nav-diagnose", classes="selected")
                yield Button("Use API", id="nav-api")
                yield Button("Help", id="nav-help")
                yield Button("Buy Me a Coffee", id="nav-support")
            with ContentSwitcher(initial="diagnose", id="views"):
                with VerticalScroll(id="diagnose", classes="page"):
                    yield Label("Paste an error", classes="section-title")
                    yield Static("Paste an error or the output from a failed command.", classes="hint")
                    yield TextArea(id="editor", tab_behavior="focus")
                    with Horizontal(classes="actions"):
                        yield Button("Diagnose offline", id="analyze", variant="primary")
                        yield Button("Review API request", id="review-api")
                    yield Static(id="progress", markup=False)
                    yield Static(id="result")
                with VerticalScroll(id="api", classes="page"):
                    yield Label("Model provider", classes="section-title")
                    yield Select([(target.label, name) for name, target in API_PROVIDERS.items()],
                                 allow_blank=False, value=self.draft_provider, id="provider")
                    yield Label("Model ID", id="model-label")
                    yield Input(self._draft_model(),
                                placeholder="A model enabled on your account", id="model")
                    yield Label("API key", id="key-label")
                    yield Input(password=True, id="api-key")
                    key_hint = ("Saved in a private file for your Linux user."
                                if sys.platform.startswith("linux") else "A key entered here stays in this session.")
                    yield Static(key_hint, classes="hint")
                    with Horizontal(classes="actions"):
                        yield Button("Save API settings", id="save-api", variant="primary")
                    yield Static(id="api-message", markup=False)
                with VerticalScroll(id="help", classes="page"):
                    yield Label("Help", classes="section-title")
                    guide = Text()
                    for command, help_text in _HELP:
                        guide.append(command + "\n", style="bold")
                        guide.append(help_text + "\n\n")
                    yield Static(guide, id="help-detail")
                with VerticalScroll(id="support", classes="page"):
                    yield Label("Buy Me a Coffee", classes="section-title")
                    yield Static("Support the project through Buy Me a Coffee.", classes="hint")
                    yield Static(COFFEE_URL, id="coffee-link", markup=False)
                    with Horizontal(classes="actions"):
                        yield Button("Open in browser", id="open-coffee", variant="primary")
                    yield Static(id="support-message", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#result").display = False
        self._update_provider()
        self.query_one("#editor", TextArea).focus()

    def on_resize(self, event: Resize) -> None:
        self.screen.set_class(event.size.width < 76, "compact")

    def action_view(self, view: str) -> None:
        if isinstance(self.screen, RequestReview):
            return
        self.query_one("#views", ContentSwitcher).current = view
        for button in self.query("#nav Button"):
            button.set_class(button.id == f"nav-{view}", "selected")
        selector = {"diagnose": "#editor", "api": "#provider", "help": "#nav-help", "support": "#open-coffee"}
        self.query_one(selector[view]).focus()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "provider" and isinstance(event.value, str):
            if event.value != self.draft_provider:
                self.draft_provider = event.value
                self.query_one("#model", Input).value = self._draft_model()
                self.query_one("#api-key", Input).value = ""
                self._message("#api-message", "")
            self._key_hint()

    def _draft_model(self) -> str:
        if self.settings.provider == self.draft_provider:
            return self.settings.model
        return API_PROVIDERS[self.draft_provider].suggested_model

    def _key_hint(self) -> None:
        key_env = API_PROVIDERS[self.draft_provider].key_env
        self.query_one("#api-key", Input).placeholder = f"Paste a key or set {key_env}"

    def _update_provider(self) -> None:
        target = self.settings.target
        self.query_one("#indicator", Static).update(target.label if target else "Local rules")
        self.query_one("#review-api", Button).display = bool(target and target.remote)
        self._key_hint()

    def _message(self, selector: str, message: str, *, error: bool = False) -> None:
        widget = self.query_one(selector, Static)
        widget.update(message)
        widget.set_class(error, "error")
        if message and selector == "#api-message":
            widget.scroll_visible(animate=False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button = event.button.id or ""
        if button.startswith("nav-"):
            self.action_view(button.removeprefix("nav-"))
        elif button == "save-api":
            self._save_api()
        elif button in {"analyze", "review-api"}:
            self._diagnose(use_api=button == "review-api")
        elif button == "open-coffee":
            try:
                with external_launch() as env:
                    if env is None:
                        opened = webbrowser.open(COFFEE_URL)
                    else:
                        Popen(["xdg-open", COFFEE_URL], env=env, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL)
                        opened = True
            except (OSError, webbrowser.Error):
                opened = False
            self._message("#support-message", "Opening in your browser." if opened else "Copy the link into your browser.")

    def _save_api(self) -> None:
        model = self.query_one("#model", Input).value.strip()
        field = self.query_one("#api-key", Input)
        entered = field.value.strip()
        session_key = entered or (self.session_key if self.settings.provider == self.draft_provider else "")
        target = API_PROVIDERS[self.draft_provider]
        key = session_key or saved_api_key(self.draft_provider) or os.environ.get(target.key_env, "")
        if not valid_key(key):
            self._message("#api-message", f"Enter an API key or set {target.key_env}.", error=True)
            field.focus()
            return
        if not model or key in model:
            self._message("#api-message", "Enter your provider's model ID in the Model ID field.", error=True)
            self.query_one("#model", Input).focus()
            return
        try:
            self.settings = configure_api(self.settings, self.draft_provider, model, key=entered)
        except (ConfigError, OSError) as error:
            self._message("#api-message", str(error), error=True)
            return
        self.session_key = session_key
        field.value = ""
        self._update_provider()
        self._message("#api-message", "Saved. Open Diagnose to review an API request.")

    def _diagnose(self, *, use_api: bool) -> None:
        if self.busy:
            return
        editor = self.query_one("#editor", TextArea)
        if not editor.text.strip():
            self._message("#progress", "Paste error text to diagnose.", error=True)
            editor.focus()
            return
        settings = self.settings
        target = settings.target
        secret = self.session_key or saved_api_key(settings.provider)
        key_env = target.key_env if target else ""
        context = Failure(stderr=editor.text).redacted(key_env, secret=secret)
        launch = partial(self._start_diagnosis, context, settings, key_env, secret)
        if use_api and target and target.remote:
            if target.key_env and not valid_key(secret or os.environ.get(target.key_env, "")):
                if settings.provider in API_PROVIDERS:
                    self.action_view("api")
                    self._message("#api-message", f"Enter an API key or set {target.key_env}.", error=True)
                    self.query_one("#api-key", Input).focus()
                else:
                    self._message("#progress", f"Set {target.key_env} to use the API.", error=True)
                return
            preview = preview_text(context, target.label, target.endpoint, settings.model)
            self.push_screen(RequestReview(preview), lambda approved: launch(True) if approved else None)
        else:
            launch(bool(target and not target.remote))

    def _start_diagnosis(self, context: Failure, settings: Settings, key_env: str, secret: str, use_model: bool) -> None:
        self.busy = True
        self.query_one("#analyze", Button).disabled = True
        self.query_one("#review-api", Button).disabled = True
        self._message("#progress", "Analyzing error…")
        self._run_analysis(context, settings, key_env, secret, use_model)

    @work(thread=True)
    def _run_analysis(self, context: Failure, settings: Settings, key_env: str, secret: str, use_model: bool) -> None:
        worker = get_current_worker()

        def stream_started() -> None:
            if not worker.is_cancelled:
                self.call_from_thread(self._message, "#progress", "Receiving diagnosis…")

        result, provider, warning = analyze(
            context, settings, use_model=use_model, api_key=secret, on_stream=stream_started,
        )
        content = diagnosis_text(result, provider, key_env, secret=secret)
        try:
            storage.save(result, context.status, provider, settings.history_limit, key_env, secret=secret)
        except (OSError, sqlite3.Error):
            warning = (warning + " Could not save this diagnosis to history.").strip()
        if not worker.is_cancelled:
            self.call_from_thread(self._show_result, content, warning)

    def _show_result(self, content: Text, warning: str) -> None:
        self.busy = False
        self.query_one("#analyze", Button).disabled = False
        self.query_one("#review-api", Button).disabled = False
        self._message("#progress", warning, error=bool(warning))
        result = self.query_one("#result", Static)
        result.update(content)
        result.display = True
        result.scroll_visible(top=True, animate=False)
