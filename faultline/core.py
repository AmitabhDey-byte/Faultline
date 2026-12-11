import os
import re
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints
from rich.text import Text

CAPTURE_LIMIT = 8192
COMMAND_LIMIT = 2048

_TERMINAL_CODES = re.compile(
    r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|\x1b[@-_]|[\x00-\x08\x0b-\x1f\x7f-\x9f]"
)
_SECRET_NAME = (
    r"(?:[\w-]*?(?:api[_-]?key|access[_-]?key|token|pass(?:word|wd|phrase)|"
    r"secret|credential|private[_-]?key)[\w-]*)"
)
_SECRET_HEADER = re.compile(
    r"""(?im)(["']?\b(?:authorization|proxy-authorization|cookie|set-cookie)["']?[ \t]*:[ \t]*).+"""
    r"|^([ \t]*" + _SECRET_NAME + r"[ \t]*:[ \t]*).+"
)
_WORD_PART = r"""(?:"(?:\\.|[^"\\])*"|'[^']*'|[^\s"',;|&()<>{}\]]++)"""
_SECRET_VALUE = re.compile(
    r"""(?i)\b(""" + _SECRET_NAME + r""")(["']?[ \t]*[:=][ \t]*)"""
    r"""(?!\[REDACTED\])""" + _WORD_PART + "++"
)
_SECRET_FLAGS = re.compile(
    r"""(?i)(--""" + _SECRET_NAME + r""")(=|[ \t]+)(?!\[REDACTED\])""" + _WORD_PART + "++"
)
_QUOTED_SECRET = re.compile(
    r"""(?i)(['"])((?:--)?""" + _SECRET_NAME + r"""=)[^\n]*?\1""" + _WORD_PART + "*+"
)
_TOKEN = re.compile(
    r"(?i)\bBearer[ \t]+[a-z0-9._~+/=-]+"
    r"|\b(?:sk-(?:proj-)?|gh[pousr]_|github_pat_|glpat-|xox[baprs]-|xai-|flc_)[A-Za-z0-9_-]{10,}"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"
    r"|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"
)
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [^\n-]*PRIVATE KEY-----.*?(?:-----END [^\n-]*PRIVATE KEY-----|\Z)", re.S
)
_URL_CREDENTIALS = re.compile(r"(?i)(\b[\w+.-]+://)[^/\s@]+@")


def redact(text: str, key_env: str = "", *, secret: str = "") -> str:
    clean = _TERMINAL_CODES.sub("", text.replace("\r\n", "\n"))
    known_secrets = {
        value
        for name, value in os.environ.items()
        if value and (name == key_env or (len(value) >= 8 and re.fullmatch(_SECRET_NAME, name, re.I)))
    }
    if secret:
        known_secrets.add(secret)
    clean = _PRIVATE_KEY.sub("[REDACTED PRIVATE KEY]", clean)
    clean = _URL_CREDENTIALS.sub(r"\1[REDACTED]@", clean)
    clean = _SECRET_HEADER.sub(r"\1\2[REDACTED]", clean)
    clean = _QUOTED_SECRET.sub(r"\1\2[REDACTED]\1", clean)
    clean = _SECRET_VALUE.sub(r"\1\2[REDACTED]", clean)
    clean = _SECRET_FLAGS.sub(r"\1\2[REDACTED]", clean)
    clean = _TOKEN.sub("[REDACTED]", clean)
    for value in sorted(known_secrets, key=len, reverse=True):
        clean = clean.replace(value, "[REDACTED]")
    return clean


@dataclass(frozen=True)
class Failure:
    command: str = ""
    status: int | None = None
    stdout: str | None = None
    stderr: str | None = None
    terminal_output: str | None = None

    def redacted(self, key_env: str = "", *, secret: str = "") -> "Failure":
        return Failure(
            command=redact(self.command, key_env, secret=secret)[:COMMAND_LIMIT],
            status=self.status,
            stdout=None if self.stdout is None else redact(self.stdout, key_env, secret=secret)[-CAPTURE_LIMIT:],
            stderr=None if self.stderr is None else redact(self.stderr, key_env, secret=secret)[-CAPTURE_LIMIT:],
            terminal_output=(None if self.terminal_output is None
                             else redact(self.terminal_output, key_env, secret=secret)[-CAPTURE_LIMIT:]),
        )


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=700)]


class Diagnosis(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    error_type: ShortText
    summary: ShortText
    root_cause: ShortText
    solution: ShortText
    why: ShortText
    confidence: Literal["low", "medium", "high"]


def diagnosis_text(result: Diagnosis, provider: str, key_env: str = "", *, secret: str = "") -> Text:
    content = Text()
    for label, value in (
        ("Error type", result.error_type), ("Summary", result.summary), ("Root cause", result.root_cause),
        ("Suggested solution", result.solution), ("Why it should work", result.why),
    ):
        content.append(f"{label}\n", style="bold")
        content.append(f"{redact(value, key_env, secret=secret)}\n\n")
    content.append(f"Confidence: {result.confidence.title()}  ·  Provider: {provider}")
    return content


def preview_text(failure: Failure, label: str, endpoint: str, model: str) -> Text:
    preview = Text(f"Provider: {label}\nEndpoint: {endpoint}\nModel: {model}")
    for field, value in (
        ("Command", failure.command), ("Exit status", failure.status),
        ("Stdout tail", failure.stdout), ("Stderr tail", failure.stderr),
        ("Terminal output tail", failure.terminal_output),
    ):
        if value is not None and value != "":
            preview.append(f"\n\n{field}\n", style="bold")
            preview.append(str(value))
    return preview


_MISSING_MODULE = re.compile(r"""ModuleNotFoundError:\s*No module named ['"]([\w.]+)['"]""")


def diagnose_local(failure: Failure) -> Diagnosis:
    streams = (failure.stderr or "", failure.stdout or "", failure.terminal_output or "")
    for output in streams:
        if module := _MISSING_MODULE.search(output):
            name = module[1]
            package = name.partition(".")[0]
            solution = (
                "python -m pip install torch"
                if name == "torch"
                else f"Activate the intended environment and install the distribution that provides {package}."
            )
            return Diagnosis(
                error_type="Python import error",
                summary=f"Python could not import {name}.",
                root_cause="The module is unavailable on the active interpreter’s import path.",
                solution=solution,
                why="Installing the dependency in that interpreter’s environment makes it available to your script.",
                confidence="high",
            )
    output = "\n".join(streams)
    if failure.status == 127 or re.search(r": (?:command not found|not found)$", output, re.M):
        return Diagnosis(
            error_type="Command not found",
            summary="A command could not be found.",
            root_cause="The executable may be missing, misspelled, or outside PATH.",
            solution="Check the spelling and run command -v for the executable. Check its installation and PATH.",
            why="The shell and process launcher use PATH to resolve executable names.",
            confidence="high" if "command not found" in output else "medium",
        )
    if re.search(r"PermissionError:|permission denied", output, re.I) or failure.status == 126:
        return Diagnosis(
            error_type="Access or execution error",
            summary="A file operation or command could not complete.",
            root_cause="The file may lack the needed permissions, or the executable may be unusable.",
            solution="Check ownership, permissions, and file type for the path mentioned by the command.",
            why="The operating system needs access to the file and a usable format to execute it.",
            confidence="medium",
        )
    if re.search(r"FileNotFoundError:|No such file or directory", output, re.I):
        return Diagnosis(
            error_type="File not found",
            summary="A required path could not be found.",
            root_cause="The path may be wrong, relative to a different directory, or missing.",
            solution="Check the path and your working directory. Confirm that the file has been created.",
            why="Relative paths are resolved from the process’s working directory.",
            confidence="medium",
        )
    return Diagnosis(
        error_type="Unclassified failure",
        summary=(f"The command exited with status {failure.status}."
                 if failure.status is not None else "The supplied text did not match a built-in error pattern."),
        root_cause="The available context is insufficient to identify a cause.",
        solution=(
            "Pass the error text to faultline diagnose, or use faultline run if it is safe to repeat the command."
            if not output.strip()
            else "Read the first error and check the command’s documentation for that message or exit status."
        ),
        why="The error message or documented status can narrow down where execution failed.",
        confidence="low",
    )
