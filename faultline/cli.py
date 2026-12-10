import os
import shlex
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
from .cloud import Cloudflare
from .config import ConfigError, Settings, as_toml, config_path, load_settings, set_setting
from .core import COMMAND_LIMIT, Failure, diagnose_local, redact
from .llm import InferenceError, OpenAICompatible, Provider

app = typer.Typer(
    help="Explain failed Linux terminal commands.",
    add_completion=False,
    pretty_exceptions_show_locals=False,
)
cloud_app = typer.Typer(help="Buy and check prepaid Cloudflare credits.")
app.add_typer(cloud_app, name="cloud")
terminal = Console(stderr=True, highlight=False, markup=False, emoji=False)
output = Console(highlight=False, markup=False, emoji=False)


def warn(message: str) -> None:
    terminal.print(Text(f"Faultline: {message}", style="yellow"))


@contextmanager
def checked() -> Iterator[None]:
    try:
        yield
    except (ConfigError, InferenceError, OSError, sqlite3.Error) as error:
        warn(redact(str(error)))
        raise typer.Exit(1) from None


def confirm(question: str, *, default: bool = False) -> bool:
    if not sys.stderr.isatty():
        return False
    try:
        with open("/dev/tty", encoding="utf-8", errors="replace") as tty:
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


def show_diagnosis(failure: Failure, settings: Settings, cloud: bool | None = None) -> None:
    target = settings.target
    key_env = target.key_env if target else ""
    context = failure.redacted(key_env)
    result = None
    provider_name = "Local rules"
    if target and (not target.remote or cloud is not False):
        paid = settings.provider == "cloudflare"
        consent = not target.remote or cloud is True or settings.auto_cloud
        if not consent and sys.stderr.isatty():
            model = "Selected by the service" if paid else settings.model
            preview = Text(f"Provider: {target.label}\nEndpoint: {target.endpoint}\nModel: {model}")
            for label, value in (
                ("Command", context.command), ("Exit status", context.status),
                ("Stdout tail", context.stdout), ("Stderr tail", context.stderr),
            ):
                if value is not None and value != "":
                    preview.append(f"\n\n{label}\n", style="bold")
                    preview.append(str(value))
            terminal.print(Panel(preview, title="Faultline · Cloud request", border_style="blue"))
            question = "Send this context and spend one prepaid credit?" if paid else "Send this diagnostic context?"
            consent = confirm(question)
        if consent:
            try:
                provider: Provider = Cloudflare(settings) if paid else OpenAICompatible(settings)
                result = provider.diagnose(context)
                provider_name = target.label
            except InferenceError as error:
                hint = " Check faultline cloud status or buy credits with faultline cloud buy." if paid else ""
                warn(f"{error}.{hint} Using local diagnosis.")
    elif cloud:
        warn("cloud inference is unconfigured. Using local diagnosis.")
    if result is None:
        result = diagnose_local(context)

    content = Text()
    for label, value in (
        ("Error type", result.error_type), ("Summary", result.summary), ("Root cause", result.root_cause),
        ("Suggested solution", result.solution), ("Why it should work", result.why),
    ):
        content.append(f"{label}\n", style="bold")
        content.append(f"{redact(value, key_env)}\n\n")
    content.append(f"Confidence: {result.confidence.title()}  ·  Provider: {provider_name}", style="dim")
    terminal.print(Panel(content, title="Faultline · Analysis", title_align="left", border_style="blue"))
    try:
        storage.save(result, context.status, provider_name, settings.history_limit, key_env)
    except (OSError, sqlite3.Error) as error:
        warn(f"could not save history. {redact(str(error))}")


@app.callback(invoke_without_command=True)
def welcome(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        output.print(ctx.get_help())


@app.command()
def init(
    shell_name: Annotated[str | None, typer.Option("--shell", help="Shell to install, bash or zsh.")] = None,
    rc: Annotated[Path | None, typer.Option("--rc", help="Override the startup file path.")] = None,
) -> None:
    """Install the interactive shell hook for your user."""
    with checked():
        if shell_name is None:
            chosen = shell.active_shell()
        elif shell_name == "bash":
            chosen = "bash"
        elif shell_name == "zsh":
            chosen = "zsh"
        else:
            raise ConfigError("--shell must be bash or zsh")
        path = shell.install(chosen, rc)
        output.print(f"Faultline is configured in {path}. Open a new {chosen} session to activate it.")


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
    if not sys.platform.startswith("linux"):
        warn("faultline run is supported on Linux")
        raise typer.Exit(2)
    try:
        status, stdout, stderr = shell.execute(argv, capture=not passthrough)
    except FileNotFoundError:
        status, stdout, stderr = 127, None, "command not found"
        warn("executable or its interpreter was not found")
    except OSError as error:
        status, stdout, stderr = 126, None, error.strerror or "could not execute the command"
        warn(redact(stderr))
    if status < 0:
        number = -status
        if number != signal.SIGKILL:
            signal.signal(number, signal.SIG_DFL)
        os.kill(os.getpid(), number)
        raise typer.Exit(128 + number)
    if status:
        try:
            show_diagnosis(Failure(shlex.join(argv), status, stdout, stderr), resolve_settings(), cloud)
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
                terminal.print(f"Automatic cloud consent enabled for {settings.target.endpoint}.")
                if settings.provider == "cloudflare":
                    terminal.print("Each successful Cloudflare diagnosis spends one prepaid credit.")
            if key == "history_limit":
                storage.recent(settings.history_limit, clear=settings.history_limit == 0)
        elif key is not None:
            if key not in Settings.model_fields:
                raise ConfigError("unknown setting. Run faultline config to list the available keys.")
            output.print(getattr(settings, key))
            return
        output.print(as_toml(settings), end="")


@cloud_app.command("buy")
def buy_credits() -> None:
    """Create or resume a hosted UPI checkout."""
    with checked():
        checkout = Cloudflare(load_settings()).checkout(buy=True)
        if checkout.checkout_url is not None and checkout.amount_minor is not None and checkout.credits is not None:
            rupees, paise = divmod(checkout.amount_minor, 100)
            output.print(f"Pay ₹{rupees}.{paise:02d} over UPI for {checkout.credits} diagnostic credits.")
            output.print(Text(checkout.checkout_url))
            output.print("After paying, run faultline cloud status to verify your payment.")
        else:
            output.print(f"Available credits: {checkout.balance}")
            if checkout.amount_minor is not None:
                output.print("Checkout pending. Run faultline cloud buy again to resume it.")


@cloud_app.command("status")
def cloud_status() -> None:
    """Verify a pending payment and show the remaining credits."""
    with checked():
        checkout = Cloudflare(load_settings()).checkout()
        output.print(f"Available credits: {checkout.balance}")
        if checkout.amount_minor is not None:
            output.print("Checkout pending. Run faultline cloud buy to resume it.")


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
    if not sys.stderr.isatty() or not 1 <= status <= 255:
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
    if confirm(f"Faultline · Command failed ({status}). Ask Faultline to explain?", default=True):
        show_diagnosis(Failure(command, status), settings)


def main() -> None:
    app()
