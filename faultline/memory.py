import hashlib
import json
import os
import re
import shlex
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .core import Failure, missing_module, redact
from .git_context import redact_remote_urls


_PROJECT_MARKERS = (".git", ".hg", "pyproject.toml", "package.json", "Cargo.toml", "go.mod", "composer.json")
_ENVIRONMENT_KEYS = ("VIRTUAL_ENV", "CONDA_PREFIX", "PYTHONHOME", "PYTHONPATH", "PYTHONNOUSERSITE", "PYENV_VERSION")
_PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?(?:\.exe)?\Z", re.I)
_PROGRAM = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,47}\Z")
_OPTION = re.compile(r"-{1,2}[A-Za-z][A-Za-z0-9_-]{0,30}\Z")
_HOME = re.compile(r"(?i)(?:[a-z]:[\\/]users[\\/]|/(?:home|Users)/)[^\\/\r\n'\"<>]+")
_EMAIL = re.compile(r"\b[\w.+%-]+@[\w.-]+\.[a-z]{2,}\b", re.I)
_VOLATILE = re.compile(
    r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b|"
    r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?\b|"
    r"\b(?:line|pid|request[-_ ]?id)\s*[:=#]?\s*\d+\b|\b0x[0-9a-f]+\b",
    re.I,
)
_PATH = re.compile(r"""['"](?:[a-z]:[\\/]|/)[^'"\r\n]+['"]|(?:[a-z]:[\\/]|(?<!\w)/)[^\s'"<>]+""", re.I)
_ERROR_LINE = re.compile(
    r"\b\w+(?:Error|Exception):|^\s*(?:error|fatal)\b|"
    r"command not found|permission denied|no such file or directory|"
    r"\b(?:failed|failure|timed out|refused|could not|not found|denied)\b",
    re.I,
)


def _digest(value: object) -> str:
    serialized = json.dumps(value, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()


def private_text(
    value: str, key_env: str = "", *, secret: str = "", arguments: tuple[str, ...] = (),
) -> str:
    value = _HOME.sub("[HOME]", redact_remote_urls(redact(value, key_env, secret=secret)))
    value = _EMAIL.sub("[REDACTED]", value)
    for argument in arguments:
        value = re.sub(rf"(?<![\w-]){re.escape(argument)}(?![\w-])", "[REDACTED]", value)
    return value


def _tokens(command: str) -> list[str]:
    try:
        return shlex.split(command, posix=os.name != "nt")
    except ValueError:
        return []


def _program(token: str) -> str:
    basename = re.split(r"[/\\]", token.strip('"'))[-1]
    if _PROGRAM.fullmatch(basename) and redact(basename) == basename:
        return basename
    return "[command]"


def _command_shape(tokens: list[str]) -> str:
    if not tokens:
        return ""
    shown = [_program(tokens[0])]
    for token in tokens[1:25]:
        option, separator, _ = token.partition("=")
        if _OPTION.fullmatch(option) and redact(option) == option:
            shown.append(f"{option}=[REDACTED]" if separator else option)
        else:
            shown.append("[REDACTED]")
    if len(tokens) > 25:
        shown.append("…")
    return " ".join(shown)


def _signature(failure: Failure) -> tuple[str, bool]:
    if failure.pipeline is None and (module := missing_module(failure)):
        return _digest(("v1", "python-import", module)), True
    if failure.git and failure.git.issue:
        return _digest(("v1", "git", failure.git.operation, failure.git.issue)), True
    if failure.status == 127 and failure.command and failure.pipeline is None:
        return _digest(("v1", "command-not-found")), True
    lines = [line for stream in (failure.stderr, failure.terminal_output, failure.stdout)
             for line in (stream or "").splitlines() if _ERROR_LINE.search(line)]
    evidence = tuple(
        " ".join(_VOLATILE.sub(" <value> ", _PATH.sub(" <path> ", private_text(line))).casefold().split())[:500]
        for line in lines[-4:]
    )
    stages = tuple(
        (index, stage.status, stage.kind) for index, stage in enumerate(failure.pipeline.stages, 1) if stage.status
    ) if failure.pipeline else ()
    return _digest(("v1", failure.status, stages, evidence)), bool(evidence or stages)


def _project(cwd: Path) -> Path:
    try:
        for directory in (cwd, *cwd.parents)[:32]:
            if any((directory / marker).exists() for marker in _PROJECT_MARKERS):
                return directory
    except OSError:
        pass
    return cwd


def _path_id(path: Path) -> str:
    return os.path.normcase(str(path))


def _interpreter(tokens: list[str], cwd: Path, executable: str | None) -> tuple | None:
    if not tokens or not _PYTHON.fullmatch(_program(tokens[0])):
        return None
    try:
        location = executable or shutil.which(tokens[0].strip('"'))
        if location is None:
            return None
        path = cwd / location
        info = path.stat()
        config = path.parent.parent / "pyvenv.cfg"
        settings = ""
        if config.is_file():
            with config.open("rb") as file:
                settings = hashlib.sha256(file.read(4096)).hexdigest()
        return _path_id(path), info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size, settings
    except OSError:
        return None


@dataclass(frozen=True)
class MemoryContext:
    signature: str
    project_id: str
    scope: str
    command: str
    context: str
    matchable: bool
    private_arguments: tuple[str, ...] = field(repr=False)


def identify(
    failure: Failure, *, argv: list[str] | None = None,
    cwd: Path | None = None, executable: str | None = None,
) -> MemoryContext:
    try:
        cwd = (cwd or Path.cwd()).resolve()
    except (OSError, RuntimeError):
        cwd = None
    tokens = argv if argv is not None else _tokens(failure.command)
    resolver = _interpreter(tokens, cwd, executable) if cwd is not None and not failure.pipeline else None
    signature, evidence = _signature(failure)
    directory = _path_id(cwd) if cwd is not None else ""
    project = _digest(_path_id(_project(cwd))) if cwd is not None else ""
    runtime = resolver if resolver is not None else os.environ.get("PATH", "")
    environment = tuple(os.environ.get(key, "") for key in _ENVIRONMENT_KEYS)
    git = failure.git.fields() if failure.git else {}
    pipeline = failure.pipeline
    # Exact invocation and directory make normalized messages safe to compare.
    scope = _digest((sys.platform, directory, failure.command, runtime, environment, git,
                     (pipeline.shell, pipeline.pipefail) if pipeline else None))
    stages = [stage.status for stage in pipeline.stages] if pipeline else []
    context = json.dumps({
        "status": failure.status, "runtime": "Python interpreter" if resolver else "shell context",
        "git_operation": git.get("operation"), "pipeline_statuses": stages,
    }, separators=(",", ":"))
    if pipeline:
        stage_words = [_tokens(stage.command or "") for stage in pipeline.stages]
        command = " | ".join(_command_shape(words) or "[command unavailable]" for words in stage_words)
        arguments = [arg for words in stage_words for arg in words[1:]]
    else:
        command = _command_shape(tokens)
        arguments = tokens[1:]
    values = {arg.partition("=")[2] if arg.startswith("-") and "=" in arg else arg
              for arg in arguments if not _OPTION.fullmatch(arg)}
    private_arguments = tuple(sorted(
        (value for value in values if 3 <= len(value) <= 512 and "REDACTED" not in value),
        key=lambda value: (-len(value), value),
    )[:32])
    direct_python = bool(tokens and _PYTHON.fullmatch(_program(tokens[0])))
    matchable = bool(project and evidence and (not direct_python or resolver))
    return MemoryContext(signature, project, scope, command[:2048], context, matchable, private_arguments)
