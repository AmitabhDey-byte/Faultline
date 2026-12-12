import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from rich.text import Text

from . import shell
from .core import Diagnosis, Failure, diagnose_local, diagnosis_text, has_missing_module, missing_module, redact


_PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?(?:\.exe)?\Z", re.I)
# Import names alone cannot reliably identify a distribution on PyPI.
_PACKAGES = {
    "bs4": "beautifulsoup4",
    "dotenv": "python-dotenv",
    "httpx": "httpx",
    "numpy": "numpy",
    "pandas": "pandas",
    "PIL": "Pillow",
    "pytest": "pytest",
    "requests": "requests",
    "yaml": "PyYAML",
}
_NETWORK_ERROR = re.compile(
    r"connection (?:error|refused|reset|aborted)|could not (?:fetch URL|resolve)|"
    r"failed to establish a new connection|temporary failure in name resolution|"
    r"network is unreachable|timed?\s*out|certificate verify failed|proxyerror|"
    r"getaddrinfo failed|retrying .* after connection broken|sslerror",
    re.I,
)
_ELEVATION = {"sudo", "doas", "pkexec", "runas", "gsudo"}
_SYSTEM_COMMANDS = {
    "chgrp", "chmod", "chown", "diskpart", "dnf", "fdisk", "icacls", "mkfs", "mount",
    "netsh", "reg", "sc", "systemctl", "takeown", "umount", "yum",
}
_DESTRUCTIVE = {"dd", "del", "erase", "format", "rd", "rm", "rmdir", "shred"}
_PACKAGE_MANAGERS = {"apt", "apt-get", "brew", "cargo", "npm", "pacman", "pip", "pip3", "uv", "winget"}
_REMOVE_PACKAGE = {"autoremove", "purge", "remove", "uninstall"}
_ELEVATED_ADVICE = re.compile(r"\b(?:sudo|doas|pkexec|runas|gsudo|administrator privileges)\b", re.I)
_HIGH_RISK_ADVICE = re.compile(
    r"\b(?:rm|chmod|chown|icacls)\s+[-/\w.]|\bgit\s+(?:reset|clean|rebase|push\s+--force)\b|"
    r"\b(?:apt(?:-get)?|pip|npm|dnf|brew)\s+(?:remove|uninstall|purge|autoremove)\b",
    re.I,
)
_PROBE = (
    "from importlib.util import find_spec; import sys; "
    "print('found' if find_spec(sys.argv[1]) is not None else 'missing')"
)


def _program_name(path: str) -> str:
    return re.sub(r"\.(?:exe|cmd|bat|ps1)\Z", "", re.split(r"[/\\]", path)[-1].lower())


def command_risk(argv: tuple[str, ...]) -> tuple[str, str] | None:
    program = _program_name(argv[0])
    args = {arg.lower() for arg in argv[1:]}
    if program in _ELEVATION or {"-verb", "runas"} <= args or args & {"-verb:runas", "-verb=runas"}:
        return "Elevated commands can modify system-wide state.", "Yes"
    if program in _SYSTEM_COMMANDS:
        return "This command can change permissions or system configuration.", "May be required"
    if program in _DESTRUCTIVE:
        return "This command can permanently delete or overwrite data.", "May be required"
    if program == "git" and (
        args & {"reset", "clean", "rebase", "filter-branch", "filter-repo", "--force", "--force-with-lease", "--delete"}
        or any(arg.startswith("--force-with-lease=") for arg in args)
    ):
        return "This Git command can remove content or change history.", "No"
    if (program in _PACKAGE_MANAGERS or (_PYTHON.fullmatch(program) and "pip" in args)) and args & _REMOVE_PACKAGE:
        return "Package removal can break dependent tools or applications.", "May be required"
    return None


def _elevated() -> bool:
    if os.name == "nt":
        from ctypes import windll

        return bool(windll.shell32.IsUserAnAdmin())
    return os.geteuid() == 0


def _identity(path: str) -> tuple[int, int, int, int] | None:
    try:
        info = Path(path).stat()
    except OSError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


@dataclass(frozen=True)
class Invocation:
    argv: tuple[str, ...] = field(repr=False)
    cwd: Path = field(repr=False)
    env: dict[str, str] = field(repr=False)
    interpreter: str | None = field(repr=False)
    interpreter_identity: tuple[int, int, int, int] | None
    interactive_input: bool

    @classmethod
    def capture(cls, argv: list[str], *, interactive_input: bool) -> "Invocation":
        env = os.environ.copy()
        cwd = Path.cwd()
        resolved = shutil.which(argv[0], path=env.get("PATH"))
        # Keep the venv launcher location even if it is a symlink.
        interpreter = str(cwd / resolved) if resolved and _PYTHON.fullmatch(Path(resolved).name) else None
        return cls(tuple(argv), cwd, env, interpreter, _identity(interpreter) if interpreter else None,
                   interactive_input)

    def interpreter_unchanged(self) -> bool:
        return bool(self.interpreter and self.interpreter_identity and
                    _identity(self.interpreter) == self.interpreter_identity)


@dataclass(frozen=True)
class FixPlan:
    module: str
    package: str
    argv: tuple[str, ...] = field(repr=False)
    environment: Path = field(repr=False)


def _is_virtual_env(environment: Path) -> bool:
    try:
        return (environment / "pyvenv.cfg").is_file()
    except OSError:
        return False


def plan_fix(failure: Failure, original: Invocation) -> FixPlan | None:
    module = missing_module(failure)
    if (failure.status in {126, 127} or module not in _PACKAGES or command_risk(original.argv)
            or not original.interpreter or not original.interpreter_unchanged() or _elevated()
            or any(key.upper() == "PYTHONHOME" and value for key, value in original.env.items())):
        return None
    environment = Path(original.interpreter).parent.parent
    if not _is_virtual_env(environment):
        return None
    package = _PACKAGES[module]
    argv = (
        original.interpreter, "-I", "-m", "pip", "--isolated", "--require-virtualenv",
        "--disable-pip-version-check", "--no-input", "--no-cache-dir", "--timeout", "15", "--retries", "0",
        "install", "--only-binary=:all:", "--index-url", "https://pypi.org/simple", package,
    )
    return FixPlan(module, package, argv, environment)


def _fields(*pairs: tuple[str, str], key_env: str, secret: str) -> Text:
    content = Text()
    for label, value in pairs:
        if content:
            content.append("\n\n")
        content.append(label + "\n", style="bold")
        content.append(redact(value, key_env, secret=secret))
    return content


def _run_output(result: shell.CapturedRun) -> str:
    status = f"Exit status {result.status}." if result.status is not None else "No exit status available."
    parts = [status]
    if result.output_limited:
        parts.append("Output capture was limited to the available tails.")
    if result.stdout.strip():
        parts.append(f"Stdout tail\n{result.stdout.strip()}")
    if result.stderr.strip():
        parts.append(f"Stderr tail\n{result.stderr.strip()}")
    return "\n\n".join(parts)


def verify_fix(
    original: Invocation, failure: Failure, diagnosis: Diagnosis, *,
    approve: Callable[[str], bool | None], show: Callable[[str, Text], None], key_env: str = "", secret: str = "",
    on_outcome: Callable[[bool, bool | None, str], None] | None = None,
) -> None:
    def report(message: str) -> None:
        show("Faultline · Verification", Text(message))

    plan = plan_fix(failure, original)
    if plan is None:
        risk = command_risk(original.argv)
        if _ELEVATED_ADVICE.search(diagnosis.solution):
            risk = ("The suggested action mentions elevation.", "May be required")
        elif risk is None and _HIGH_RISK_ADVICE.search(diagnosis.solution):
            risk = ("The suggested action can alter files, permissions, packages, or history.", "May be required")
        if risk is None and _elevated():
            risk = ("Faultline is already running with elevated privileges.", "Depends on the manual action")
        show("Faultline · Fix review", _fields(
            ("What failed", diagnosis.summary), ("Likely cause", diagnosis.root_cause),
            ("Proposed solution", diagnosis.solution),
            ("Required action", "Review and apply the suggested action yourself."),
            ("Risk", f"High — {risk[0]}" if risk else "Unassessed — review the suggested action before running it."),
            ("Administrator privileges", risk[1] if risk else "Depends on the manual action"),
            key_env=key_env, secret=secret,
        ))
        report("Inconclusive. This failure has no built-in executable fix.")
        return

    def record(accepted: bool, succeeded: bool | None = None) -> None:
        if on_outcome is not None:
            on_outcome(accepted, succeeded, f"Install {plan.package} from PyPI in the original virtual environment.")

    show("Faultline · Fix review", _fields(
        ("What failed", f"Python could not import {plan.module}."),
        ("Likely cause", "The package is missing from the interpreter used by the failed command."),
        ("Proposed solution", f"Install the {plan.package} wheel from PyPI into {plan.environment}."),
        ("Command", shell.format_command(list(plan.argv))),
        ("Risk", "Medium — uses the network and changes packages and dependencies in the virtual environment."),
        ("Administrator privileges", "No"),
        ("Verification", "Check module availability after installation. A retry of your command requires separate approval."),
        key_env=key_env, secret=secret,
    ))
    try:
        approved = approve("Execute this fix?")
    except KeyboardInterrupt:
        report("Fix cancelled. Execution skipped.")
        return
    if not approved:
        if approved is False:
            record(False)
        report("Fix declined. Execution skipped." if approved is False
               else "Inconclusive. Fix execution requires approval in an interactive terminal.")
        return

    record(True)
    if not original.interpreter_unchanged() or not _is_virtual_env(plan.environment):
        report("Inconclusive. The original Python environment changed before the fix could run.")
        return
    install_env = {key: value for key, value in original.env.items() if not key.upper().startswith("PIP_")}
    install_env["PIP_CONFIG_FILE"] = os.devnull
    fix = shell.execute_quietly(plan.argv, cwd=original.cwd, env=install_env, timeout=120)
    show("Faultline · Fix command", Text(redact(_run_output(fix), key_env, secret=secret)))
    if fix.outcome != "finished" or fix.status != 0:
        if fix.outcome in {"finished", "launch_failed"}:
            record(True, False)
        reason = {
            "timed_out": "The fix command timed out.",
            "cancelled": "The fix command was cancelled.",
            "launch_failed": "The fix command could not start.",
        }.get(fix.outcome, "The fix command failed.")
        if fix.outcome == "finished" and _NETWORK_ERROR.search(f"{fix.stdout}\n{fix.stderr}"):
            reason = "The fix command failed with a network or TLS error."
        report(f"{reason} Verification stopped before retry.")
        return

    if not original.interpreter_unchanged():
        report("Inconclusive. The interpreter changed during the fix.")
        return
    probe = shell.execute_quietly(
        (plan.argv[0], "-I", "-c", _PROBE, plan.module), cwd=original.cwd, env=original.env, timeout=10,
    )
    if probe.outcome == "cancelled":
        report("Verification cancelled after the fix completed.")
        return
    availability = {"found": "The interpreter can locate the module.", "missing": "The interpreter still cannot locate the module."}
    marker = probe.stdout.strip().splitlines()[-1:] if probe.status == 0 and probe.outcome == "finished" else []
    probe_message = availability.get(marker[0] if marker else "", "The module availability check was inconclusive.")
    show("Faultline · Dependency check", Text(f"Fix command completed. {probe_message}"))
    if not original.interactive_input:
        report("Inconclusive. A retry cannot reproduce the original redirected input.")
        return

    show("Faultline · Retry review", _fields(
        ("Command", shell.format_command(list(original.argv))), ("Working directory", str(original.cwd)),
        ("Risk", "Runs your original code again with the original environment and no stdin. It may repeat side effects."),
        key_env=key_env, secret=secret,
    ))
    try:
        approved = approve("Retry the original command to verify the fix?")
    except KeyboardInterrupt:
        report("Verification cancelled before retry.")
        return
    if not approved:
        report("Inconclusive. The original command retry was declined." if approved is False
               else "Inconclusive. The retry requires approval in an interactive terminal.")
        return
    if not original.interpreter_unchanged():
        report("Inconclusive. The original interpreter changed before retry.")
        return

    retry = shell.execute_quietly(
        original.argv, executable=original.interpreter, cwd=original.cwd, env=original.env, timeout=60,
    )
    show("Faultline · Retry output", Text(redact(_run_output(retry), key_env, secret=secret)))
    if retry.outcome != "finished":
        reason = {
            "timed_out": "the retry timed out.", "cancelled": "the retry was cancelled.",
            "launch_failed": "the retry could not start.",
        }[retry.outcome]
        report(f"Inconclusive. {reason.capitalize()}")
        return
    replay_evidence = Failure(status=retry.status, stdout=retry.stdout, stderr=retry.stderr).redacted(key_env, secret=secret)
    same_error = has_missing_module(replay_evidence, plan.module)
    if retry.status == 0:
        if same_error:
            report("Inconclusive. The retry exited successfully and still printed the original error.")
        elif retry.output_limited:
            report("Inconclusive. The retry exited successfully with limited output capture.")
        else:
            record(True, True)
            report("Successful. The original command succeeded and the captured error signature disappeared.")
        return

    record(True, False)
    report("Unresolved. The original error still appears." if same_error
           else "Unresolved. The original error signature was absent from the captured retry output, and the command still failed.")
    show("Faultline · Next diagnosis", diagnosis_text(
        diagnose_local(replay_evidence), "Local rules", key_env, secret=secret,
    ))
