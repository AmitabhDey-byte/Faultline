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
from textual.widgets import Button, ContentSwitcher, Footer, Input, Label, Static, TextArea
from textual.worker import get_current_worker

from . import __version__, storage
from .backends.ollama import installed_model
from .config import (
    API_PROVIDERS, ConfigError, Settings, as_toml, config_path, configure_api, saved_api_key,
    validate, write_private,
)
from .core import Failure, diagnosis_text, ground_failure, preview_text
from .llm import analyze, valid_key
from .memory import identify, private_text
from .shell import external_launch
from .tui_art import AMBER, owl, wordmark

COFFEE_URL = "https://buymeacoffee.com/amitabh_dey"

_PROVIDERS = {
    **{name: target.label for name, target in API_PROVIDERS.items()},
    "offline": "Ollama",
    "hosted": "Faultline Hosted",
    "local": "Local rules",
    "openai-compatible": "Custom endpoint",
}

_HELP = (
    ("Diagnose", "Paste an error to get a summary, probable cause, and suggested fix."),
    ("Providers", "Choose Ollama, local rules, Faultline Hosted, Gemini, OpenAI, Grok, OpenRouter, or a custom endpoint."),
    ("faultline run -- COMMAND", "Run an executable and diagnose its captured output on failure."),
    ("faultline run --verify -- COMMAND", "Review and verify supported fixes with separate approval for a retry."),
    ("faultline shell", "Open a Linux terminal session that captures failed commands’ output."),
    ("faultline history", "See saved diagnoses. Add --clear to delete them."),
    ("faultline --help", "See all commands and flags."),
)


class RequestReview(ModalScreen[bool]):
    AUTO_FOCUS = "#cancel"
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

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "send")

    def action_cancel(self) -> None:
        self.dismiss(False)


class FaultlineApp(App[None]):
    TITLE = "Faultline"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("f1", "view('help')", "Help", key_display="F1", priority=True),
        Binding("f2", "view('diagnose')", "Diagnose", key_display="F2", priority=True),
        Binding("f3", "view('api')", "Providers", key_display="F3", priority=True),
        Binding("f4", "view('support')", "Support", key_display="F4", priority=True),
        Binding("ctrl+g", "focus_menu", "Menu", key_display="Ctrl+G", priority=True),
        Binding("ctrl+q", "quit", "Quit", key_display="Ctrl+Q", priority=True),
        Binding("left", "move_menu(-1, 0)", show=False, priority=True),
        Binding("right", "move_menu(1, 0)", show=False, priority=True),
        Binding("up", "move_menu(0, -1)", show=False, priority=True),
        Binding("down", "move_menu(0, 1)", show=False, priority=True),
        Binding("q", "quit_from_controls", show=False),
    ]
    CSS = """
    $ink: #f3ecdf;
    $muted-ink: #abb8c9;
    $canvas: #10141b;
    $card: #18212c;
    $editor: #111923;
    $outline: #49596e;
    $amber: #ffbf73;
    $amber-surface: #312820;
    $teal: #9bdfd3;
    Screen { background: $canvas; color: $ink; align: center top; }
    #layout { width: 100%; max-width: 108; height: 1fr; padding: 0 2; }
    Screen.expanded #layout { padding-top: 1; }
    #masthead { height: auto; }
    #lockup {
        height: 6; width: 100%; align: center middle;
        overflow: hidden hidden;
    }
    #banner { width: 68; height: 6; }
    #owl { display: none; width: 21; height: 7; margin-right: 3; }
    Screen.expanded #lockup { height: 7; }
    Screen.expanded #owl { display: block; }
    #statusbar { width: 100%; height: 1; }
    #owl-mark, #wordmark, #version { width: auto; height: 1; margin-right: 1; }
    #wordmark { display: none; color: $amber; text-style: bold; }
    #version { color: $muted-ink; }
    Screen.expanded #owl-mark { display: none; }
    Screen.expanded #statusbar { margin-top: 1; }
    Screen.small-brand #lockup, Screen.tools #lockup { display: none; }
    Screen.small-brand #statusbar, Screen.tools #statusbar { margin-top: 0; }
    Screen.small-brand #wordmark, Screen.tools #wordmark, Screen.tools #owl-mark { display: block; }
    #nav { layout: grid; grid-size: 4; grid-columns: 1fr; grid-gutter: 0 1; height: 3; margin: 0 0 1 0; }
    Screen.expanded #nav { margin-top: 1; }
    Screen.compact #nav { grid-size: 2; height: 6; }
    Screen.compact #layout { padding: 0 1; }
    Screen.short #nav { grid-rows: 1; height: 1; }
    Screen.short.compact #nav { height: 2; }
    Screen.short #layout { padding-top: 0; }
    Button {
        background: $card; color: $ink; border: tall $outline; min-width: 0;
        height: 3; padding: 0 1; text-style: bold;
    }
    #nav Button { width: 100%; }
    #nav Button.selected, #provider Button.selected {
        background: $amber-surface; color: $amber; border: tall $amber-surface;
    }
    #provider { layout: grid; grid-size: 4; grid-columns: 1fr; grid-rows: 3; grid-gutter: 0 1; height: 6; }
    Screen.compact #provider { grid-size: 2; height: 12; }
    Screen.short #provider { grid-rows: 1; height: 2; }
    Screen.short.compact #provider { height: 4; }
    #provider Button { width: 100%; padding: 0; }
    Screen.short #provider Button, Screen.short #nav Button { height: 1; border: none; }
    Button.-primary { background: $amber; color: $canvas; border: tall $amber; }
    Button:hover { tint: white 9%; }
    Button:focus, #nav Button.selected:focus, #provider Button.selected:focus { border: tall $teal; }
    Screen.short #nav Button:focus, Screen.short #provider Button:focus {
        border: none; color: $teal; text-style: bold underline;
    }
    Button.-active { tint: white 28%; }
    #views { height: 1fr; background: $card; border: round $outline; }
    .page { padding: 0 1 0 1; }
    .page, TextArea, #preview {
        scrollbar-background: $editor;
        scrollbar-color: $outline;
        scrollbar-color-hover: $teal;
        scrollbar-color-active: $teal;
        scrollbar-size-vertical: 1;
    }
    .section-title { text-style: bold; color: $ink; }
    .hint { color: $muted-ink; height: auto; }
    .actions { height: 3; margin: 1 0 0 0; }
    .actions Button { width: auto; margin-right: 1; }
    #api .actions { margin-top: 0; }
    Screen.narrow #diagnose .actions { layout: vertical; height: auto; }
    #editor { height: 5; }
    Screen.expanded #editor { height: 34vh; max-height: 17; }
    Screen.compact #editor, Screen.short #editor { height: 4; }
    Screen.short .actions { margin-top: 0; }
    TextArea, Input {
        background: $editor; color: $ink; border: tall $outline;
    }
    TextArea:focus, Input:focus { border: tall $teal; }
    #result { margin-top: 1; height: auto; padding: 1 2; border-left: thick $teal; background: $editor; }
    #progress, #api-message, #support-message { height: auto; color: $teal; }
    .error { color: #ffb3b3 !important; }
    #help-detail { margin: 1 0; height: auto; }
    #coffee-link { color: $teal; margin-top: 1; height: auto; }
    Footer { background: $canvas; color: $muted-ink; }
    #compact-keys { display: none; dock: bottom; height: 1; color: $muted-ink; }
    #compact-keys Button { width: auto; height: 1; padding: 0 1; border: none; background: $canvas; color: $amber; }
    #compact-keys Button:focus { color: $teal; text-style: underline; }
    #compact-views { width: auto; padding-left: 1; }
    Screen.compact Footer { display: none; }
    Screen.compact #compact-keys { display: block; }
    #size-note { display: none; height: auto; }
    Screen.tiny #layout, Screen.tiny Footer, Screen.tiny #compact-keys { display: none; }
    Screen.tiny #size-note { display: block; }
    RequestReview { align: center middle; background: $canvas 80%; }
    #review {
        background: $card; width: 90%; max-width: 78; height: 80%;
        padding: 1 1; border: round $teal;
    }
    #preview { height: 1fr; margin-top: 1; background: $editor; padding: 0 1; }
    """

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self.settings = settings
        self.session_key = ""
        self.draft_provider = settings.provider if settings.provider != "local" else None
        self.busy = False

    def compose(self) -> ComposeResult:
        with Vertical(id="layout"):
            with Vertical(id="masthead"):
                with Horizontal(id="lockup"):
                    yield Static(owl(), id="owl")
                    yield Static(wordmark(), id="banner")
                with Horizontal(id="statusbar"):
                    yield Static(Text("◉▾◉", style=AMBER), id="owl-mark")
                    yield Static("Faultline", id="wordmark")
                    yield Static(f"v{__version__}", id="version")
            with Vertical(id="nav"):
                yield Button("Diagnose", id="nav-diagnose", classes="selected")
                yield Button("Providers", id="nav-api")
                yield Button("Help", id="nav-help")
                yield Button("Buy Me a Coffee", id="nav-support")
            with ContentSwitcher(initial="diagnose", id="views"):
                with VerticalScroll(id="diagnose", classes="page"):
                    yield Label("Error output", classes="section-title")
                    yield TextArea(id="editor", tab_behavior="focus", show_line_numbers=True)
                    yield Static(id="diagnose-provider", classes="hint", markup=False)
                    with Horizontal(classes="actions"):
                        yield Button("Diagnose", id="analyze", variant="primary")
                        yield Button("Use local rules", id="local-rules")
                    yield Static(id="progress", markup=False)
                    yield Static(id="result")
                with VerticalScroll(id="api", classes="page"):
                    yield Label("Diagnosis providers", classes="section-title")
                    yield Static(id="active-provider", classes="hint", markup=False)
                    with Horizontal(id="provider"):
                        for name, label in _PROVIDERS.items():
                            yield Button(label, id=f"provider-{name}",
                                         classes="selected" if name == self.draft_provider else "")
                    yield Static(id="provider-hint", classes="hint", markup=False)
                    yield Label("Chat Completions URL", id="endpoint-label")
                    yield Input(self._draft_endpoint(), id="endpoint")
                    yield Label("Model ID", id="model-label")
                    yield Input(self._draft_model(),
                                placeholder="Enter a model ID", id="model")
                    yield Button("Detect Ollama model", id="detect-ollama")
                    yield Label("API key", id="key-label")
                    yield Input(password=True, id="api-key")
                    key_hint = ("Saved in a private file for your Linux user."
                                if sys.platform.startswith("linux") else "A key entered here stays in this session.")
                    yield Static(key_hint, id="key-hint", classes="hint")
                    yield Label("API key environment variable (optional)", id="key-env-label")
                    yield Input(self.settings.api_key_env, placeholder="MY_PROVIDER_API_KEY", id="key-env")
                    with Horizontal(classes="actions"):
                        yield Button("Save provider", id="save-api", variant="primary",
                                     disabled=self.draft_provider is None)
                    yield Static(id="api-message", markup=False)
                with VerticalScroll(id="help", classes="page"):
                    yield Label("Keyboard shortcuts", classes="section-title")
                    guide = Text()
                    guide.append("Tab / Shift+Tab", style=f"bold {AMBER}")
                    guide.append("  Move focus\n")
                    guide.append("F1–F4", style=f"bold {AMBER}")
                    guide.append("  Switch views\n")
                    guide.append("Ctrl+G", style=f"bold {AMBER}")
                    guide.append("  Focus the menu. Use arrows and Enter to select.\n")
                    guide.append("Ctrl+Q", style=f"bold {AMBER}")
                    guide.append("  Quit\n\n")
                    for command, help_text in _HELP:
                        guide.append(command + "\n", style=f"bold {AMBER}")
                        guide.append(help_text + "\n\n")
                    yield Static(guide, id="help-detail")
                with VerticalScroll(id="support", classes="page"):
                    yield Label("Buy Me a Coffee", classes="section-title")
                    yield Static(COFFEE_URL, id="coffee-link", markup=False)
                    with Horizontal(classes="actions"):
                        yield Button("Open in browser", id="open-coffee", variant="primary")
                    yield Static(id="support-message", markup=False)
        yield Footer()
        yield Static("Resize the terminal to at least 30 columns and 10 rows.", id="size-note")
        with Horizontal(id="compact-keys"):
            yield Button("Ctrl+G Menu", id="compact-menu")
            yield Button("Ctrl+Q Quit", id="compact-quit")
            yield Static("F1–F4 Views", id="compact-views")

    def on_mount(self) -> None:
        self.query_one("#result").display = False
        self._update_provider()
        self._update_draft()
        self.query_one("#editor", TextArea).focus()

    def on_resize(self, event: Resize) -> None:
        width, height = event.size
        screen = self.screen_stack[0]
        screen.set_class(width < 76, "compact")
        screen.set_class(width < 46, "narrow")
        screen.set_class(width < 76 or height < 23, "small-brand")
        screen.set_class(width >= 98 and height >= 28, "expanded")
        screen.set_class(height < 20, "short")
        screen.set_class(width < 30 or height < 10, "tiny")
        screen.query_one("#nav-support", Button).label = "Support" if width < 42 or 76 <= width < 88 else "Buy Me a Coffee"
        screen.query_one("#compact-views", Static).display = width >= 42

    def action_focus_menu(self) -> None:
        if not isinstance(self.screen, RequestReview):
            self.screen.set_focus(self.query_one("#nav Button.selected", Button))

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "move_menu":
            focused = self.focused
            return isinstance(focused, Button) and (focused.id or "").startswith(("nav-", "provider-"))
        return super().check_action(action, parameters)

    def action_move_menu(self, horizontal: int, vertical: int) -> None:
        focused = self.focused
        if focused is None or focused.parent is None:
            return
        buttons = list(focused.parent.query(Button))
        columns = 2 if self.screen.has_class("compact") else 4
        index = buttons.index(focused) + horizontal + vertical * columns
        self.screen.set_focus(buttons[index % len(buttons)])

    def action_quit_from_controls(self) -> None:
        if not isinstance(self.focused, (TextArea, Input)):
            self.exit()

    def action_view(self, view: str) -> None:
        if isinstance(self.screen, RequestReview):
            return
        self.query_one("#views", ContentSwitcher).current = view
        self.screen.set_class(view != "diagnose", "tools")
        for button in self.query("#nav Button"):
            button.set_class(button.id == f"nav-{view}", "selected")
        if view == "api":
            choice = f"#provider-{self.draft_provider}" if self.draft_provider else "#provider Button"
        else:
            choice = {"diagnose": "#editor", "help": "#nav-help", "support": "#open-coffee"}[view]
        self.query_one(choice).focus()

    def _choose_provider(self, provider: str) -> None:
        model = self.query_one("#model", Input)
        if provider != self.draft_provider:
            self.draft_provider = provider
            model.value = self._draft_model()
            self.query_one("#endpoint", Input).value = self._draft_endpoint()
            self.query_one("#api-key", Input).value = ""
            self.query_one("#key-env", Input).value = self.settings.api_key_env
            self._message("#api-message", "")
        for button in self.query("#provider Button"):
            button.set_class(button.id == f"provider-{provider}", "selected")
        self._update_draft()
        if provider in API_PROVIDERS:
            model.focus()
        elif provider in {"offline", "openai-compatible"}:
            self.query_one("#endpoint", Input).focus()

    def _draft_model(self) -> str:
        if self.settings.provider == self.draft_provider:
            return self.settings.model
        target = API_PROVIDERS.get(self.draft_provider)
        return target.suggested_model if target else ""

    def _draft_endpoint(self) -> str:
        return self.settings.offline_endpoint if self.draft_provider == "offline" else self.settings.endpoint

    def _update_draft(self) -> None:
        provider = self.draft_provider
        target = API_PROVIDERS.get(provider)
        model = bool(target or provider in {"offline", "openai-compatible"})
        endpoint = provider in {"offline", "openai-compatible"}
        for selector, enabled in (
            ("#model-label, #model", model),
            ("#endpoint-label, #endpoint", endpoint),
            ("#detect-ollama", provider == "offline"),
            ("#key-label, #api-key, #key-hint", bool(target)),
            ("#key-env-label, #key-env", provider == "openai-compatible"),
        ):
            for widget in self.query(selector):
                widget.display = enabled
                if isinstance(widget, Input):
                    widget.disabled = not enabled
        if target:
            self.query_one("#api-key", Input).placeholder = f"Paste a key or set {target.key_env}"
        self.query_one("#save-api", Button).disabled = provider is None
        self.query_one("#provider-hint", Static).update({
            None: "Choose a provider to see its settings.",
            "offline": "Use a model served on this machine. In WSL, the service must be reachable from this Linux session.",
            "hosted": "Use the hosted service without an API key. Review each request before sending it.",
            "local": "Explain errors with the built-in offline rules.",
            "openai-compatible": "Use a full Chat Completions URL and a model ID.",
        }.get(provider, "Set a model and an API key for this provider."))

    def _update_provider(self) -> None:
        provider = _PROVIDERS[self.settings.provider]
        self.query_one("#local-rules", Button).display = self.settings.target is not None
        self.query_one("#diagnose-provider", Static).update(f"Selected provider: {provider}")
        self.query_one("#active-provider", Static).update(f"Active provider: {provider}")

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
        elif button.startswith("provider-"):
            self._choose_provider(button.removeprefix("provider-"))
        elif button == "compact-menu":
            self.action_focus_menu()
        elif button == "compact-quit":
            self.exit()
        elif button == "save-api":
            self._save_provider()
        elif button == "detect-ollama":
            self._detect_ollama()
        elif button in {"analyze", "local-rules"}:
            self._diagnose(use_provider=button == "analyze")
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

    def _save_provider(self) -> None:
        provider = self.draft_provider
        if provider is None:
            return
        model_field = self.query_one("#model", Input)
        model = model_field.value.strip()
        if provider not in API_PROVIDERS:
            self._save_other_provider(provider, model)
            return
        field = self.query_one("#api-key", Input)
        entered = field.value.strip()
        session_key = entered or (self.session_key if self.settings.provider == provider else "")
        target = API_PROVIDERS[provider]
        key = session_key or saved_api_key(provider) or os.environ.get(target.key_env, "")
        if not valid_key(key):
            self._message("#api-message", f"Enter an API key or set {target.key_env}.", error=True)
            field.focus()
            return
        if not model or key in model:
            self._message("#api-message", "Enter your provider's model ID in the Model ID field.", error=True)
            model_field.focus()
            return
        try:
            self.settings = configure_api(self.settings, provider, model, key=entered)
        except (ConfigError, OSError) as error:
            self._message("#api-message", str(error), error=True)
            return
        self.session_key = session_key
        field.value = ""
        self._update_provider()
        self._message("#api-message", f"Saved {_PROVIDERS[provider]}.")

    def _save_other_provider(self, provider: str, model: str) -> None:
        endpoint = self.query_one("#endpoint", Input).value.strip()
        updates = {"provider": provider, "auto_cloud": False}
        if provider == "offline":
            updates.update(model=model, offline_endpoint=endpoint)
        elif provider == "openai-compatible":
            updates.update(model=model, endpoint=endpoint, api_key_env=self.query_one("#key-env", Input).value.strip())
        try:
            updated = validate({**self.settings.model_dump(), **updates})
            write_private(config_path(), as_toml(updated))
        except (ConfigError, OSError) as error:
            self._message("#api-message", str(error), error=True)
            return
        self.settings = updated
        self.session_key = ""
        self._update_provider()
        self._message("#api-message", f"Saved {_PROVIDERS[provider]}.")

    def _detect_ollama(self) -> None:
        endpoint = self.query_one("#endpoint", Input).value.strip()
        try:
            validate({"offline_endpoint": endpoint})
        except ConfigError as error:
            self._message("#api-message", str(error), error=True)
            return
        self._message("#api-message", "Looking for an installed Ollama model…")
        self._find_ollama_model(endpoint)

    @work(thread=True, exclusive=True, group="ollama-discovery")
    def _find_ollama_model(self, endpoint: str) -> None:
        model = installed_model(endpoint)
        if not get_current_worker().is_cancelled:
            self.call_from_thread(self._show_ollama_model, endpoint, model)

    def _show_ollama_model(self, endpoint: str, model: str | None) -> None:
        if isinstance(self.screen, RequestReview) or self.draft_provider != "offline":
            return
        if self.query_one("#endpoint", Input).value.strip() != endpoint:
            return
        if model:
            self.query_one("#model", Input).value = model
            self._message("#api-message", f"Found {model}. Save the provider to use it.")
        else:
            self._message("#api-message", "No local model found. Check that Ollama is running and has a model installed.", error=True)

    def _diagnose(self, *, use_provider: bool) -> None:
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
        if use_provider and target and target.remote:
            if target.key_env and not valid_key(secret or os.environ.get(target.key_env, "")):
                if settings.provider in API_PROVIDERS:
                    self.action_view("api")
                    self._choose_provider(settings.provider)
                    self._message("#api-message", f"Enter an API key or set {target.key_env}.", error=True)
                    self.query_one("#api-key", Input).focus()
                else:
                    self._message("#progress", f"Set {target.key_env} to use the API.", error=True)
                return
        self._set_busy(True)
        self._message("#progress", "Preparing diagnosis…")
        self._prepare_diagnosis(Failure(stderr=editor.text), settings, key_env, secret, use_provider)

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.query_one("#analyze", Button).disabled = busy
        self.query_one("#local-rules", Button).disabled = busy

    @work(thread=True)
    def _prepare_diagnosis(
        self, failure: Failure, settings: Settings, key_env: str, secret: str, use_provider: bool,
    ) -> None:
        context, _ = ground_failure(failure, key_env, secret=secret)
        if not get_current_worker().is_cancelled:
            self.call_from_thread(self._review_diagnosis, context, settings, key_env, secret, use_provider)

    def _review_diagnosis(
        self, context: Failure, settings: Settings, key_env: str, secret: str, use_provider: bool,
    ) -> None:
        target = settings.target
        launch = partial(self._start_diagnosis, context, settings, key_env, secret)
        if use_provider and target and target.remote:
            preview = preview_text(context, target.label, target.endpoint, settings.effective_model)

            def on_review(approved: bool | None) -> None:
                if approved:
                    launch(True)
                else:
                    self._set_busy(False)
                    self._message("#progress", "")

            self.push_screen(RequestReview(preview), on_review)
        else:
            launch(use_provider and target is not None)

    def _start_diagnosis(self, context: Failure, settings: Settings, key_env: str, secret: str, use_model: bool) -> None:
        self.query_one("#result").display = False
        self._message("#progress", f"Requesting diagnosis from {_PROVIDERS[settings.provider]}…"
                      if use_model else "Applying local rules…")
        self._run_analysis(context, settings, key_env, secret, use_model)

    @work(thread=True)
    def _run_analysis(self, context: Failure, settings: Settings, key_env: str, secret: str, use_model: bool) -> None:
        worker = get_current_worker()
        memory = None
        recalled = None
        memory_warning = ""
        if settings.history_limit:
            try:
                entry = identify(context)
                recalled = storage.match(entry)
                memory = entry
            except (OSError, sqlite3.Error) as error:
                memory_warning = storage.message(error)

        def stream_started() -> None:
            if not worker.is_cancelled:
                self.call_from_thread(self._message, "#progress", "Receiving diagnosis…")

        result, provider, warning = analyze(
            context, settings, use_model=use_model, api_key=secret, on_stream=stream_started,
        )
        content = diagnosis_text(result, provider, key_env, secret=secret)
        if recalled is not None:
            previous = Text("Faultline · Memory\n", style="bold")
            previous.append(private_text(recalled.recalled(), key_env, secret=secret) + "\n\n")
            previous.append(content)
            content = previous
        if memory is not None:
            try:
                storage.save(result, context.status, provider, settings.history_limit, key_env, secret=secret, memory=memory)
            except (OSError, sqlite3.Error) as error:
                memory_warning = storage.message(error)
        warning = " ".join(filter(None, (warning, memory_warning)))
        if not worker.is_cancelled:
            self.call_from_thread(self._show_result, content, warning)

    def _show_result(self, content: Text, warning: str) -> None:
        self._set_busy(False)
        self._message("#progress", warning, error=bool(warning))
        result = self.query_one("#result", Static)
        result.update(content)
        result.display = True
        result.scroll_visible(top=True, animate=False)
