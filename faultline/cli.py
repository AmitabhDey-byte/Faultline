import json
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
from .backends.ollama import installed_model
from .config import ConfigError, Settings, as_toml, config_path, load_settings, saved_api_key, set_setting
from .context import SourceWindow
from .context.paths import project_root
from .core import COMMAND_LIMIT, Failure, diagnosis_text, format_grounding, ground_failure, preview_text, redact
from .editor.backup_manager import apply_patch, undo as undo_patch
from .editor.contract import CodePatch
from .editor.diff_engine import preview_patch
from .fixes import Invocation, command_risk, verify_fix
from .git_context import collect_git_context
from .llm import analyze, valid_key
from .memory import identify, private_text
from .pipeline import collect_pipeline, include_pipe_errors, pipeline_details
from .runner.shell_hook import choice, open_editor
from .runner.watcher import watch as watch_command

app = typer.Typer(
    help="Explain failed terminal commands.",
    add_completion=False,
    pretty_exceptions_show_locals=False,
)
terminal = Console(stderr=True, highlight=False, markup=False, emoji=False)
output = Console(highlight=False, markup=False, emoji=False)
memory_app = typer.Typer(help="Search and manage local Error Memory.", no_args_is_help=False)
app.add_typer(memory_app, name="memory")


def warn(message: str) -> None:
    terminal.print(Text(f"Faultline: {message}", style="yellow"))


@contextmanager
def checked() -> Iterator[None]:
    try:
        yield
    except sqlite3.Error as error:
        warn(storage.message(error))
        raise typer.Exit(1) from None
    except (ConfigError, OSError) as error:
        warn(redact(str(error)))
        raise typer.Exit(1) from None


def _read_confirmation(question: str, *, default: bool = False) -> bool | None:
    if not sys.stderr.isatty():
        return None
    try:
        with open("CONIN$" if os.name == "nt" else "/dev/tty", encoding="utf-8", errors="replace") as tty:
            terminal.print(f"{question} [{'Y/n' if default else 'y/N'}] ", end="")
            answer = tty.readline()
    except OSError:
        return None
    if not answer:
        return None
    return bool(answer) and (default if not answer.strip() else answer.strip().lower() in {"y", "yes"})


def confirm(question: str, *, default: bool = False) -> bool:
    try:
        return bool(_read_confirmation(question, default=default))
    except KeyboardInterrupt:
        return False


def resolve_settings() -> Settings:
    try:
        return load_settings()
    except (ConfigError, OSError) as error:
        warn(f"{redact(str(error))}. Using local diagnosis for this request.")
        return Settings(history_limit=0)


def show_diagnosis(
    failure: Failure, settings: Settings, cloud: bool | None = None, *, hook_prompt: bool = False,
    argv: list[str] | None = None,
    verification: Invocation | None = None,
    allow_patch: bool = False,
    acknowledged: bool = False,
) -> bool:
    if cloud is False and settings.provider == "hosted":
        if model := installed_model(settings.offline_endpoint):
            settings = settings.model_copy(update={"provider": "offline", "model": model, "auto_cloud": False})
    target = settings.target
    key_env = target.key_env if target else ""
    secret = saved_api_key(settings.provider)
    context = None
    source = None
    allow_patch = allow_patch and sys.stderr.isatty()
    consent = False
    reviewed = False
    if target and (not target.remote or cloud is not False):
        key = secret or os.environ.get(key_env, "")
        key_available = not key_env or valid_key(key)
        if not key_available:
            warn(f"{target.label} needs a valid API key. Open Providers or set {key_env}. Using local rules.")
        else:
            consent = not target.remote or cloud is True or settings.auto_cloud
        if key_available and not consent and sys.stderr.isatty():
            context, source = ground_failure(failure, key_env, secret=secret, argv=argv, allow_patch=allow_patch)
            preview = preview_text(context, target.label, target.endpoint, settings.effective_model)
            terminal.print(Panel(preview, title="Faultline · API request", border_style="blue"))
            question = f"Ask Faultline to explain with {target.label}?" if hook_prompt else "Send this diagnostic context?"
            consent = confirm(question)
            reviewed = True
            if hook_prompt and not consent:
                return False
            if not consent:
                warn(f"{target.label} request skipped. Using local rules.")
        elif key_available and not consent:
            warn(f"{target.label} requires approval. Use --cloud to approve this request. Using local rules.")
    elif cloud:
        warn("API inference is unconfigured. Using local rules.")
    if hook_prompt and not reviewed and not acknowledged:
        label = f" with {target.label}" if consent and target else ""
        summary = (
            f"Pipeline exit {failure.status}."
            if failure.pipeline else f"Command failed ({failure.status})."
        )
        question = f"Faultline · {summary} Ask Faultline to explain{label}?"
        if not confirm(question, default=True):
            return False
    if context is None:
        context, source = ground_failure(failure, key_env, secret=secret, argv=argv, allow_patch=allow_patch)

    memory = None
    if settings.history_limit:
        try:
            entry = identify(
                context, argv=argv, cwd=verification.cwd if verification else None,
                executable=verification.interpreter if verification else None,
            )
            recalled = storage.match(entry)
            memory = entry
            if recalled is not None:
                terminal.print(Panel(
                    Text(private_text(recalled.recalled(), key_env, secret=secret)),
                    title="Faultline · Memory", title_align="left",
                ))
        except (OSError, sqlite3.Error) as error:
            warn(storage.message(error))

    def stream_started() -> None:
        if target and sys.stderr.isatty():
            terminal.print(Text(f"Receiving diagnosis from {target.label}…", style="dim"))

    result, provider_name, warning = analyze(
        context, settings, use_model=consent, api_key=secret, on_stream=stream_started,
    )
    if warning:
        warn(warning)
    if context.grounding:
        terminal.print(Panel(Text(format_grounding(context.grounding)), title="Faultline · Project context"))
    if context.pipeline is not None:
        details = Text(pipeline_details(context.pipeline))
        if context.terminal_output:
            details.append("\n\nShared terminal output (tail)\n", style="bold")
            details.append(context.terminal_output[-1200:])
        terminal.print(Panel(details, title="Faultline · Pipeline", title_align="left"))
    content = diagnosis_text(result, provider_name, key_env, secret=secret)
    terminal.print(Panel(content, title="Faultline · Analysis", title_align="left", border_style="blue"))
    error_id = None
    if memory is not None:
        try:
            error_id = storage.save(
                result, context.status, provider_name, settings.history_limit, key_env, secret=secret, memory=memory,
            )
        except (OSError, sqlite3.Error) as error:
            warn(storage.message(error))
    if verification is not None:
        def record_outcome(accepted: bool, succeeded: bool | None, action: str) -> None:
            nonlocal error_id
            if error_id is not None:
                try:
                    storage.record_fix(error_id, accepted, succeeded, action)
                except (OSError, sqlite3.Error) as error:
                    error_id = None
                    warn(storage.message(error))

        verify_fix(
            verification, context, result, approve=_read_confirmation,
            show=lambda title, details: terminal.print(Panel(details, title=title, title_align="left")),
            key_env=key_env, secret=secret, on_outcome=record_outcome,
        )
    if source is not None and result.patch is not None and allow_patch:
        retry = shell.format_command(argv) if argv is not None and command_risk(tuple(argv)) is None else None
        return review_patch(source, result.patch, retry=retry, key_env=key_env, secret=secret) and retry is not None
    return False


def review_patch(
    source: SourceWindow, proposal: CodePatch, *, retry: str | None = None, key_env: str = "", secret: str = "",
) -> bool:
    try:
        if any(redact(line, key_env, secret=secret) != line for line in proposal.replacement_lines):
            raise ValueError("the proposed replacement contains text that cannot be shown safely")
        patch = preview_patch(source, proposal)
        content = Text(redact(proposal.plain_explanation, key_env, secret=secret) + "\n\n")
        for line in patch.diff:
            style = "green" if line.startswith("+") else "red" if line.startswith("-") else (
                "cyan" if line.startswith("@@") else None
            )
            content.append(redact(line, key_env, secret=secret) + "\n", style=style)
        git = collect_git_context("git status", "", cwd=source.root)
        if git and git.uncommitted_changes:
            content.append("\nThe repository has uncommitted changes.", style="yellow")
        if retry is not None:
            content.append("\nRerun command\n", style="bold")
            content.append(redact(retry, key_env, secret=secret) + "\n")
            content.append("Rerunning can repeat the command's side effects.\n")
        action = "Apply and rerun" if retry is not None else "Apply fix"
        terminal.print(Panel(content, title="Faultline · Patch review"))
        terminal.print(f"[A]{action[1:]}  [E]dit in EDITOR  [S]kip (default)", end=" ")
        selected = choice()
        terminal.print()
        if selected == "e":
            if open_editor(source):
                warn("the editor returned an error")
        elif selected == "a":
            apply_patch(patch)
            terminal.print(Text(f"Applied patch to {source.relative}. Undo with faultline undo."))
            return True
    except (OSError, ValueError) as error:
        warn(f"patch skipped. {redact(str(error), key_env, secret=secret)}")
    return False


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
    shell_name: Annotated[str | None, typer.Option("--shell", help="Bash, Zsh, Fish, or PowerShell.")] = None,
    rc: Annotated[Path | None, typer.Option("--rc", help="Override the startup file path.")] = None,
    capture: Annotated[bool | None, typer.Option("--capture/--no-capture", help="Capture output in new Bash terminals.")] = None,
) -> None:
    """Install the interactive shell hook for your user."""
    with checked():
        chosen = shell.select_shell(shell_name)
        if os.name == "nt" and chosen != "powershell":
            raise ConfigError("use PowerShell in Windows or run this command from the Linux shell in WSL")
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
        if chosen not in {"bash", "zsh"}:
            raise ConfigError("terminal capture currently uses Bash or Zsh. Use faultline init for Fish or PowerShell.")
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
    cloud: Annotated[bool | None, typer.Option("--cloud/--local", help="Allow remote inference or keep diagnosis offline.")] = None,
    passthrough: Annotated[bool, typer.Option("--passthrough", help="Inherit terminal streams. Diagnose from status only.")] = False,
    verify: Annotated[bool, typer.Option("--verify", help="Review a supported fix and verify it after approval.")] = False,
) -> None:
    """Run one process and diagnose a failure while streaming its output."""
    if os.name != "nt" and not sys.platform.startswith("linux"):
        warn("faultline run is supported on Linux and Windows")
        raise typer.Exit(2)
    original = None
    if verify:
        try:
            original = Invocation.capture(argv, interactive_input=sys.stdin.isatty())
        except OSError as error:
            warn(f"could not preserve command context for verification. {redact(str(error))}")
    def review(status: int, stdout: str | None, stderr: str | None) -> bool:
        try:
            command = shell.format_command(argv)
            return show_diagnosis(
                Failure(command, status, stdout, stderr), resolve_settings(), cloud, argv=argv,
                verification=original, allow_patch=not verify,
            )
        except KeyboardInterrupt:
            return False

    raise typer.Exit(watch_command(
        lambda: _execute_original(argv, passthrough=passthrough, executable=original.interpreter if original else None),
        review,
    ))


def _execute_original(
    argv: list[str], *, passthrough: bool, executable: str | None,
) -> tuple[int, str | None, str | None]:
    try:
        status, stdout, stderr = shell.execute(
            argv, capture=not passthrough, executable=executable,
        )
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
    return status, stdout, stderr


@app.command()
def watch(
    argv: Annotated[list[str], typer.Argument(metavar="COMMAND [ARGS]...")],
    cloud: Annotated[bool | None, typer.Option("--cloud/--local", help="Allow remote inference or keep diagnosis offline.")] = None,
) -> None:
    """Watch a foreground command and restart it after applying a reviewed patch."""
    run(argv, cloud, passthrough=False, verify=False)


@app.command()
def undo() -> None:
    """Restore the latest Faultline patch in the current project."""
    with checked():
        try:
            restored = undo_patch(project_root(Path.cwd().resolve()))
        except ValueError as error:
            raise ConfigError(str(error)) from None
        output.print(Text(f"Restored {restored}." if restored else "No Faultline patch to undo in this project."))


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


@memory_app.callback(invoke_without_command=True)
def memory_overview(
    ctx: typer.Context,
    limit: Annotated[int, typer.Option(min=1, max=100, help="Number of recent errors to show.")] = 5,
) -> None:
    """Show local Error Memory statistics and recent diagnoses."""
    if ctx.invoked_subcommand is not None:
        return
    with checked():
        entries, signatures, verified, unsuccessful = storage.memory_counts()
        output.print(
            f"Saved errors {entries} · Signatures {signatures} · "
            f"Verified fixes {verified} · Unsuccessful fixes {unsuccessful}"
        )
        rows = storage.memory_records(limit)
        if rows:
            table = Table("ID", "Time (UTC)", "Category", "Fix", "Summary", box=None)
            for row in rows:
                table.add_row(
                    row.id[:8], row.timestamp[:19].replace("T", " "), Text(private_text(row.category)),
                    row.outcome, Text(private_text(row.summary)),
                )
            output.print(table)


@memory_app.command("search")
def memory_search(
    query: Annotated[str, typer.Argument(help="Text, error ID, command, or signature to find.")],
    limit: Annotated[int, typer.Option(min=1, max=100, help="Maximum matches to show.")] = 10,
) -> None:
    """Search redacted diagnoses and previous fixes on this machine."""
    if not query.strip():
        raise typer.BadParameter("enter text or an error ID to search")
    with checked():
        rows = storage.memory_records(limit, query=query.strip())
        if not rows:
            output.print("No matching errors.")
        for row in rows:
            details = Text(private_text(row.recalled()))
            if row.command:
                details.append(f"\n\nCommand\n{private_text(row.command)}")
            details.append(f"\n\nFix outcome · {row.outcome}    Project · {row.project_id[:12] or 'Unknown'}")
            title = Text(f"{private_text(row.category)} · {row.timestamp[:10]} · {row.id[:8]}")
            content = Panel(details, title=title, title_align="left")
            output.print(content)


@memory_app.command("clear")
def memory_clear(
    yes: Annotated[bool, typer.Option("--yes", help="Confirm deletion without prompting.")] = False,
) -> None:
    """Clear Error Memory and its shared local diagnosis history."""
    if not yes and not confirm("Clear Faultline Error Memory and history?"):
        output.print("Memory clear skipped. Use --yes to confirm in a script.")
        return
    with checked():
        storage.clear_history()
        output.print("Faultline Error Memory and history cleared.")


@app.command()
def version() -> None:
    """Show the installed Faultline version."""
    output.print(f"Faultline {__version__}")


@app.command("_hook", hidden=True)
def hook(
    status: int,
    pipeline_shell: Annotated[str | None, typer.Option("--pipeline-shell")] = None,
    stages: Annotated[str, typer.Option("--stages")] = "",
    pipefail: Annotated[bool, typer.Option("--pipefail")] = False,
    manual: Annotated[bool, typer.Option("--manual")] = False,
    record: Annotated[bool, typer.Option("--record")] = False,
) -> None:
    if ((not manual and not sys.platform.startswith("linux")) or not sys.stderr.isatty()
            or not 0 <= status <= 255 or status == 130 or (status == 0 and not stages)):
        return
    error = None
    if record:
        try:
            evidence = json.loads(sys.stdin.buffer.read(32769).decode("utf-8-sig"))
            command = evidence["command"]
            error = evidence.get("stderr")
            if not isinstance(command, str) or (error is not None and not isinstance(error, str)):
                return
        except (AttributeError, KeyError, ValueError, TypeError, RecursionError):
            return
    else:
        command = sys.stdin.read(COMMAND_LIMIT * 2 + 1).rstrip("\n")
    if len(command) > COMMAND_LIMIT * 2:
        command = ""
    pipeline = (
        collect_pipeline(command, status, shell=pipeline_shell, statuses=stages, pipefail=pipefail)
        if pipeline_shell in {"bash", "zsh"} else None
    )
    if status == 0 and (pipeline is None or not pipeline.should_diagnose):
        # Keep the shell's last failure when this pipeline needs no diagnosis.
        raise typer.Exit(1)
    terminal_output = None
    capturing = sys.platform.startswith("linux") and bool(os.environ.get("FAULTLINE_TERMINAL_SESSION"))
    if capturing:
        from .terminal_session import output_tail, remember_output

        terminal_output = output_tail(last_failure=manual)
    if pipeline is not None:
        pipeline = include_pipe_errors(pipeline, terminal_output)
        if not pipeline.should_diagnose:
            raise typer.Exit(1)
    if capturing and not manual:
        remember_output()
    try:
        settings = load_settings()
    except (ConfigError, OSError) as error:
        warn(redact(str(error)))
        return
    if not settings.auto_detect and not manual:
        return
    show_diagnosis(Failure(command, status, stderr=error, terminal_output=terminal_output, pipeline=pipeline),
                   settings, hook_prompt=True, allow_patch=True, acknowledged=manual)


def main() -> None:
    app()
