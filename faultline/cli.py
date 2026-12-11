import os
import signal
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Iterator

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import __version__, shell, storage
from .config import ConfigError, Settings, as_toml, config_path, load_settings, saved_api_key, set_setting
from .core import COMMAND_LIMIT, Failure, diagnosis_text, preview_text, redact
from .llm import analyze

app = typer.Typer(
    help="Explain failed terminal commands.",
    add_completion=False,
    pretty_exceptions_show_locals=False,
)
terminal = Console(stderr=True, highlight=False, markup=False, emoji=False)
output = Console(highlight=False, markup=False, emoji=False)


def warn(message: str) -> None:
    terminal.print(Text(f"Faultline: {message}", style="yellow"))


@contextmanager
def checked() -> Iterator[None]:
    try:
        yield
    except (ConfigError, OSError, sqlite3.Error) as error:
        warn(redact(str(error)))
        raise typer.Exit(1) from None


def confirm(question: str, *, default: bool = False) -> bool:
    if not sys.stderr.isatty():
        return False
    try:
        with open("CONIN$" if os.name == "nt" else "/dev/tty", encoding="utf-8", errors="replace") as tty:
            terminal.print(f"{question} [{'Y/n' if default else 'y/N'}] ", end="")
            answer = tty.readline()
    except (OSError, KeyboardInterrupt):
        return False
    return bool(answer) and (default if not answer.strip() else answer.strip().lower() in {"y", "yes"})


def resolve_settings() -> Settings:
    try:
        return load_settings()
    except (ConfigError, OSError) as error:
        warn(f"{redact(str(error))}. Using local diagnosis for this request.")
        return Settings(history_limit=0)


def show_diagnosis(
    failure: Failure, settings: Settings, cloud: bool | None = None, *, hook_prompt: bool = False,
    argv: list[str] | None = None,
) -> None:
    target = settings.target
    key_env = target.key_env if target else ""
    secret = saved_api_key(settings.provider)
    context = None
    consent = False
    reviewed = False
    if target and (not target.remote or cloud is not False):
        key_available = not key_env or bool(secret or os.environ.get(key_env))
        if not key_available:
            warn(f"{target.label} needs an API key. Open Use API in Faultline or set {key_env}.")
        else:
            consent = not target.remote or cloud is True or settings.auto_cloud
        if key_available and not consent and sys.stderr.isatty():
            context = failure.prepared(key_env, secret=secret, argv=argv)
            preview = preview_text(context, target.label, target.endpoint, settings.model)
            terminal.print(Panel(preview, title="Faultline · API request", border_style="blue"))
            question = f"Ask Faultline to explain with {target.label}?" if hook_prompt else "Send this diagnostic context?"
            consent = confirm(question)
            reviewed = True
            if hook_prompt and not consent:
                return
    elif cloud:
        warn("API inference is unconfigured. Using local rules.")
    if hook_prompt and not reviewed:
        label = f" with {target.label}" if consent and target else ""
        question = f"Faultline · Command failed ({failure.status}). Ask Faultline to explain{label}?"
        if not confirm(question, default=True):
            return
    if context is None:
        context = failure.prepared(key_env, secret=secret, argv=argv)

    def stream_started() -> None:
        if target and sys.stderr.isatty():
            terminal.print(Text(f"Receiving diagnosis from {target.label}…", style="dim"))

    result, provider_name, warning = analyze(
        context, settings, use_model=consent, api_key=secret, on_stream=stream_started,
    )
    if warning:
        warn(warning)
    content = diagnosis_text(result, provider_name, key_env, secret=secret)
    terminal.print(Panel(content, title="Faultline · Analysis", title_align="left", border_style="blue"))
    try:
        storage.save(result, context.status, provider_name, settings.history_limit, key_env, secret=secret)
    except (OSError, sqlite3.Error) as error:
        warn(f"could not save history. {redact(str(error))}")


@app.callback(invoke_without_command=True)
def welcome(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        if sys.stdin.isatty() and sys.stdout.isatty():
            from .tui import FaultlineApp

            FaultlineApp(resolve_settings()).run()
        else:
            typer.echo(ctx.get_help())


@app.command()
def init(
    shell_name: Annotated[str | None, typer.Option("--shell", help="Shell to install, bash or zsh.")] = None,
    rc: Annotated[Path | None, typer.Option("--rc", help="Override the startup file path.")] = None,
    capture: Annotated[bool | None, typer.Option("--capture/--no-capture", help="Capture output in new Bash terminals.")] = None,
) -> None:
    """Install the interactive shell hook for your user."""
    with checked():
        if not sys.platform.startswith("linux"):
            raise ConfigError("shell hooks are available in Bash and Zsh on Linux and WSL")
        chosen = shell.select_shell(shell_name)
        path = shell.install(chosen, rc, executable=shell.launcher_path(), capture=capture)
        output.print(f"Faultline is configured in {path}. Open a new {chosen} session to activate it.")


@app.command("shell")
def open_shell(
    shell_name: Annotated[str | None, typer.Option("--shell", help="Shell to open, bash or zsh.")] = None,
    login: Annotated[bool, typer.Option("--login", hidden=True)] = False,
) -> None:
    """Open an interactive Linux shell that can diagnose failed commands’ output."""
    with checked():
        if not sys.platform.startswith("linux") or not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
            raise ConfigError("faultline shell requires an interactive Linux terminal")
        if os.environ.get("FAULTLINE_TERMINAL_SESSION"):
            raise ConfigError("this terminal session already captures output")
        from . import terminal_session

        chosen = shell.select_shell(shell_name)
        if login and chosen != "bash":
            raise ConfigError("--login is available for Bash")
        executable = shell.launcher_path()
        output.print("Faultline shell is active. Type exit to return.")
        raise typer.Exit(terminal_session.run(chosen, executable, login=login))


@app.command()
def diagnose(
    text: Annotated[str | None, typer.Argument(help="Error text. Omit to read stdin.")] = None,
    cloud: Annotated[bool | None, typer.Option("--cloud/--local", help="Allow remote inference or stay offline.")] = None,
) -> None:
    """Diagnose error text from an argument or stdin."""
    with checked():
        if text is None and sys.stdin.isatty():
            terminal.print("Paste error text, then press Ctrl+D.")
        supplied = text if text is not None else shell.read_tail(sys.stdin.buffer)
        if not supplied.strip():
            raise ConfigError("supply error text as an argument or on stdin")
        show_diagnosis(Failure(stderr=supplied), resolve_settings(), cloud)


@app.command()
def run(
    argv: Annotated[list[str], typer.Argument(metavar="COMMAND [ARGS]...")],
    cloud: Annotated[bool | None, typer.Option("--cloud/--local", help="Allow remote inference or stay offline.")] = None,
    passthrough: Annotated[bool, typer.Option("--passthrough", help="Inherit terminal streams. Diagnose from status only.")] = False,
) -> None:
    """Run a command and diagnose a failure while streaming its output."""
    if os.name != "nt" and not sys.platform.startswith("linux"):
        warn("faultline run is supported on Linux and Windows")
        raise typer.Exit(2)
    try:
        status, stdout, stderr = shell.execute(argv, capture=not passthrough)
    except FileNotFoundError:
        status, stdout, stderr = 127, None, "command not found"
        warn("executable or its interpreter was not found")
    except OSError as error:
        status, stdout, stderr = 126, None, error.strerror or "could not execute the command"
        warn(redact(stderr))
    if os.name == "nt":
        if status in {130, 0xC000013A, -1073741510}:
            raise typer.Exit(130)
    elif status < 0:
        number = -status
        if number != signal.SIGKILL:
            signal.signal(number, signal.SIG_DFL)
        os.kill(os.getpid(), number)
        raise typer.Exit(128 + number)
    if status:
        try:
            command = shell.format_command(argv)
            show_diagnosis(Failure(command, status, stdout, stderr), resolve_settings(), cloud, argv=argv)
        except KeyboardInterrupt:
            pass
    raise typer.Exit(status)


@app.command()
def config(
    key: Annotated[str | None, typer.Argument(help="Configuration key.")] = None,
    value: Annotated[str | None, typer.Argument(help="Value to set.")] = None,
) -> None:
    """Print settings or update one value with config KEY VALUE."""
    with checked():
        settings = load_settings()
        if key is not None and value is not None:
            settings = set_setting(settings, key, value)
            if key == "auto_cloud" and settings.auto_cloud and settings.target:
                terminal.print(f"Automatic API consent enabled for {settings.target.endpoint}.")
            if key == "history_limit":
                storage.recent(settings.history_limit, clear=settings.history_limit == 0)
        elif key is not None:
            if key not in Settings.model_fields:
                raise ConfigError("unknown setting. Run faultline config to list the available keys.")
            output.print(getattr(settings, key))
            return
        output.print(as_toml(settings), end="")


@app.command()
def history(
    limit: Annotated[int | None, typer.Option(min=1, max=10000, help="Maximum rows to show.")] = None,
    clear: Annotated[bool, typer.Option("--clear", help="Delete all saved diagnoses.")] = False,
) -> None:
    """Show or clear locally saved diagnostic summaries."""
    with checked():
        if clear:
            storage.recent(0, clear=True)
            output.print("Faultline history cleared.")
            return
        maximum = load_settings().history_limit
        rows = storage.recent(maximum)
        if not rows:
            output.print("No saved diagnoses.")
            return
        table = Table("Time (UTC)", "Exit", "Provider", "Confidence", "Summary", box=None)
        for timestamp, status, provider, confidence, summary in rows[:limit]:
            table.add_row(
                timestamp[:19].replace("T", " "), "—" if status is None else str(status),
                provider, confidence.title(), Text(redact(summary)),
            )
        output.print(table)


@app.command()
def version() -> None:
    """Show the installed Faultline version."""
    output.print(f"Faultline {__version__}")


@app.command("_hook", hidden=True)
def hook(status: int) -> None:
    if not sys.platform.startswith("linux") or not sys.stderr.isatty() or not 1 <= status <= 255:
        return
    try:
        settings = load_settings()
    except (ConfigError, OSError) as error:
        warn(redact(str(error)))
        return
    if not settings.auto_detect:
        return
    command = sys.stdin.read(COMMAND_LIMIT * 2 + 1).rstrip("\n")
    if len(command) > COMMAND_LIMIT * 2:
        command = ""
    from .terminal_session import output_tail

    show_diagnosis(Failure(command, status, terminal_output=output_tail()), settings, hook_prompt=True)


def main() -> None:
    app()
