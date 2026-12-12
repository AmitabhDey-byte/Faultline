import os
import re
from dataclasses import asdict, dataclass, replace
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints
from rich.text import Text

from .context import SourceWindow, inspect_error
from .context.redactor import redact_paths_and_connections
from .editor.contract import CodePatch
from .git_context import GitContext, collect_git_context, redact_remote_urls
from .pipeline import PipelineContext, pipeline_details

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
    return redact_paths_and_connections(clean)


@dataclass(frozen=True)
class Failure:
    command: str = ""
    status: int | None = None
    stdout: str | None = None
    stderr: str | None = None
    terminal_output: str | None = None
    git: GitContext | None = None
    pipeline: PipelineContext | None = None
    grounding: dict | None = None

    def prepared(
        self, key_env: str = "", *, secret: str = "", argv: list[str] | None = None,
    ) -> "Failure":
        evidence = "\n".join(
            _TERMINAL_CODES.sub("", (value or "")[-CAPTURE_LIMIT:])
            for value in (self.stderr, self.stdout, self.terminal_output)
        )
        git = self.git
        if git is None and self.pipeline is None:
            git = collect_git_context(self.command, evidence, argv=argv)
        elif git is None:
            failed = [stage.command for stage in self.pipeline.stages if stage.kind == "failed"]
            if len(failed) == 1 and failed[0] and re.match(r"git\s", failed[0]):
                git = collect_git_context(failed[0], evidence)
        return replace(self, git=git).redacted(key_env, secret=secret)

    def redacted(self, key_env: str = "", *, secret: str = "") -> "Failure":
        def clean(value: str) -> str:
            value = redact(value, key_env, secret=secret)
            return redact_remote_urls(value) if self.git is not None or self.pipeline is not None else value

        pipeline = self.pipeline
        if pipeline is not None:
            pipeline = replace(pipeline, stages=tuple(
                replace(stage, command=clean(stage.command)[:512]) if stage.command else stage
                for stage in pipeline.stages
            ))

        return Failure(
            command=clean(self.command)[:COMMAND_LIMIT],
            status=self.status,
            stdout=None if self.stdout is None else clean(self.stdout)[-CAPTURE_LIMIT:],
            stderr=None if self.stderr is None else clean(self.stderr)[-CAPTURE_LIMIT:],
            terminal_output=None if self.terminal_output is None else clean(self.terminal_output)[-CAPTURE_LIMIT:],
            git=(replace(self.git, branch=clean(self.git.branch)[:160])
                 if self.git is not None and self.git.branch is not None else self.git),
            pipeline=pipeline,
            grounding=self.grounding,
        )

    def payload(self) -> dict:
        context = asdict(self)
        if self.git and self.git.fields():
            context["git"] = self.git.fields()
        else:
            context.pop("git")
        if self.pipeline is None:
            context.pop("pipeline")
        if self.grounding is None:
            context.pop("grounding")
        return context


def ground_failure(
    failure: Failure, key_env: str = "", *, secret: str = "", argv: list[str] | None = None,
    allow_patch: bool = False,
) -> tuple[Failure, SourceWindow | None]:
    evidence = "\n".join(_TERMINAL_CODES.sub("", (value or "")[-CAPTURE_LIMIT:])
                         for value in (failure.stderr, failure.terminal_output, failure.stdout))
    prepared = failure.prepared(key_env, secret=secret, argv=argv)
    context, source = inspect_error(evidence, argv, lambda text: redact(text, key_env, secret=secret))
    if context is not None and source is not None and allow_patch:
        context["patch_review"] = True
    return replace(prepared, grounding=context), source


ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=700)]


class Diagnosis(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    error_type: ShortText
    summary: ShortText
    root_cause: ShortText
    solution: ShortText
    why: ShortText
    confidence: Literal["low", "medium", "high"]
    patch: CodePatch | None = None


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
        ("Shared terminal output tail" if failure.pipeline else "Terminal output tail", failure.terminal_output),
    ):
        if value is not None and value != "":
            preview.append(f"\n\n{field}\n", style="bold")
            preview.append(str(value))
    if failure.pipeline is not None:
        preview.append("\n\nPipeline\n", style="bold")
        preview.append(pipeline_details(failure.pipeline))
    if failure.git and failure.git.fields():
        preview.append("\n\nGit context\n", style="bold")
        preview.append("\n".join(
            f"{field.replace('_', ' ').capitalize()}: {str(value).replace('_', ' ') if field in {'issue', 'remote_access'} else value}"
            for field, value in failure.git.fields().items()
        ))
    if failure.grounding:
        preview.append("\n\nProject context\n", style="bold")
        preview.append(format_grounding(failure.grounding, excerpt=True))
    return preview


def format_grounding(grounding: dict, *, excerpt: bool = False) -> str:
    lines = []
    if source := grounding.get("source"):
        lines.append(f"{source['file']}:{source['line']}")
        if excerpt:
            lines.extend(f"{line_number:>4}  {line}"
                         for line_number, line in enumerate(source["lines"], source["first_line"]))
    if versions := grounding.get("versions"):
        lines.extend(f"{name} · {version}" for name, version in versions.items())
    return "\n".join(lines)


_MISSING_MODULE = re.compile(r"""ModuleNotFoundError:\s*No module named ['"]([\w.]+)['"]""")


def missing_module(failure: Failure) -> str | None:
    for output in (failure.stderr, failure.stdout, failure.terminal_output):
        if output and (match := _MISSING_MODULE.search(output)):
            return match[1]
    return None

_GIT_ADVICE = {
    "authentication": (
        "Git authentication failed",
        "The remote rejected credentials or Git could not obtain them.",
        "Check your credential manager and account. For SSH, check which key your SSH agent offers.",
        "A valid credential or matching SSH key lets Git authenticate to the remote.",
    ),
    "permission": (
        "Git remote access denied",
        "The operation was denied by the remote, its access policy, or an intervening server.",
        "Check your repository role, token permissions, and branch protection rules.",
        "Repository and branch policies can restrict an operation even with valid credentials.",
    ),
    "remote_not_found": (
        "Git remote not found or private",
        "The repository address may be wrong, or the remote may hide it from your account.",
        "Verify the configured remote address privately and confirm your account has repository access.",
        "A correct address and an authorized account allow the server to identify the repository.",
    ),
    "unreachable": (
        "Git remote unreachable",
        "Git reported a DNS or connection failure before it could complete the remote operation.",
        "Check the remote host address, network connection, and any required VPN or proxy.",
        "Git needs to resolve and connect to the host before it can exchange repository data.",
    ),
    "diverged": (
        "Git push rejected",
        "The remote reported that the update would not fast-forward its branch.",
        "Review the local and remote commits and choose how to integrate the remote changes before retrying.",
        "Preserving the remote commits lets Git advance the remote branch without discarding history.",
    ),
    "no_upstream": (
        "Git upstream missing",
        "The current local branch has no upstream set for this operation.",
        "Use git branch -vv to review tracking and choose the intended remote branch.",
        "Tracking identifies the remote branch Git should compare with or use by default.",
    ),
    "conflicts": (
        "Git merge conflicts",
        "Git has unresolved entries in the index.",
        "Run git status to find the conflicting paths. Review and resolve them before continuing the operation.",
        "The in-progress operation can continue once Git has a resolved version of each conflicting path.",
    ),
    "would_overwrite": (
        "Git would overwrite local changes",
        "The requested operation would replace files with local edits or untracked content.",
        "Review git status and git diff. Preserve the affected work before retrying.",
        "Git protects local content that would be overwritten by the requested operation.",
    ),
    "identity": (
        "Git commit identity missing",
        "Git could not determine an author or committer identity.",
        "Check user.name and user.email in git config and review any author or committer environment overrides.",
        "Git needs an identity to attribute a commit.",
    ),
    "nothing_staged": (
        "Git has nothing staged to commit",
        "Git reported that there are no staged changes to record.",
        "Use git status and git diff --cached to review what would be included in a commit.",
        "An ordinary commit records changes from the index.",
    ),
    "detached": (
        "Git HEAD is detached",
        "HEAD points directly to a commit, so there is no current branch for this operation.",
        "Check git status and identify the branch or commit you intend to use before retrying.",
        "Commands that depend on the current branch need an explicit destination or a checked-out branch.",
    ),
    "no_remote": (
        "Git remote missing",
        "Git could not determine a configured destination for the remote operation.",
        "Check git remote and git branch -vv and identify the intended destination.",
        "Git needs a remote or an explicit repository address for the operation.",
    ),
    "no_repository": (
        "Git repository not found",
        "The Git command could not locate a repository for the supplied working directory.",
        "Check your working directory or the path supplied to git -C.",
        "Running from the intended repository makes its Git metadata available.",
    ),
}


def diagnose_git(git: GitContext) -> Diagnosis | None:
    issue = git.issue
    if issue is None:
        if git.in_repository is False and git.operation in {
            "add", "am", "branch", "checkout", "cherry-pick", "commit", "fetch", "merge", "pull",
            "push", "rebase", "remote", "restore", "revert", "stash", "status", "switch", "tag",
        }:
            issue = "no_repository"
        elif git.merge_conflicts and git.operation in {"am", "checkout", "cherry-pick", "commit", "merge",
                                                     "pull", "rebase", "revert", "switch"}:
            issue = "conflicts"
        elif git.operation == "commit" and git.author_identity_configured is False:
            issue = "identity"
    if advice := _GIT_ADVICE.get(issue):
        title, cause, solution, why = advice
        summary = "Git could not complete the requested operation."
        if issue == "diverged" and git.behind:
            branch = f"Branch {git.branch}" if git.branch else "The local branch"
            summary = (f"{branch} is {git.ahead} ahead and {git.behind} behind its locally recorded upstream."
                       if git.ahead else f"{branch} is {git.behind} behind its locally recorded upstream.")
        return Diagnosis(
            error_type=title, summary=summary, root_cause=cause, solution=solution, why=why,
            confidence="medium" if issue == "remote_not_found" or git.issue is None else "high",
        )
    if git.operation == "push":
        if git.detached_head:
            summary = "HEAD is detached."
        elif git.behind:
            summary = f"The local branch is {git.behind} behind its locally recorded upstream."
        elif git.remote_configured is False:
            summary = "Git has no configured remote for this push."
        elif git.upstream_configured is False:
            summary = "The local branch has no configured upstream."
        else:
            return None
        return Diagnosis(
            error_type="Git push failed", summary=summary,
            root_cause="The push failed and the available output does not identify the reason.",
            solution="Review the push error and use git branch -vv to check tracking and divergence.",
            why="Tracking and the recorded remote branch help interpret push destination and history errors.",
            confidence="low",
        )
    if git.operation in {"checkout", "switch"} and git.uncommitted_changes:
        return Diagnosis(
            error_type="Git branch change failed",
            summary="The working tree has uncommitted changes.",
            root_cause="Git may have blocked the requested change to protect local files.",
            solution="Review the original error, git status, and git diff before retrying.",
            why="The error identifies whether the target branch would overwrite local content.",
            confidence="low",
        )
    return None


def has_missing_module(failure: Failure, module: str) -> bool:
    return any(
        match[1] == module
        for output in (failure.stderr, failure.stdout, failure.terminal_output)
        for match in _MISSING_MODULE.finditer(output or "")
    )


_EMPTY_INPUT = re.compile(
    r"EmptyDataError:\s*No columns to parse|EOFError:\s*EOF when reading a line|"
    r"\b(?:no input data|input (?:is|was) empty|empty input)\b",
    re.I,
)


def diagnose_pipeline(failure: Failure, pipeline: PipelineContext) -> Diagnosis:
    nonzero = [(index, stage) for index, stage in enumerate(pipeline.stages, 1) if stage.status]
    failed = [(index, stage) for index, stage in nonzero if stage.kind == "failed"]
    matches = any(stage.kind == "no_match" for _, stage in nonzero)
    broken_pipe = any(stage.kind == "broken_pipe" for _, stage in nonzero)
    evidence = "\n".join(stream for stream in (failure.stderr, failure.stdout, failure.terminal_output) if stream)
    solution = "Review the identified stages and the shared output. Check each failing stage's input and arguments."

    if failed:
        lead = "Pipeline stage failure"
        if _EMPTY_INPUT.search(evidence):
            cause = "The shared output reports empty input. Check what the upstream stages produced."
        elif any(stage.status in {126, 127} for _, stage in failed):
            cause = "A stage reported a command lookup or launch problem."
        elif matches:
            cause = "A search stage reported no matches. A downstream stage may have received empty input."
        else:
            cause = "At least one stage reported an unexpected nonzero status. The shared output may identify its cause."
            if len(failed) == 1:
                detail = diagnose_local(replace(failure, status=None, pipeline=None))
                if detail.confidence != "low":
                    cause = f"The shared output suggests this cause. {detail.root_cause}"[:700]
                    solution = detail.solution
    elif broken_pipe:
        lead = "Pipeline may have a broken pipe"
        cause = "A downstream command may have closed the pipe before its producer finished writing."
    elif matches:
        lead = "Pipeline search found no matches"
        cause = "A search stage reported no matching input. Downstream stages may have received no data."
    else:
        lead = "Pipeline returned a nonzero status"
        cause = "A condition or comparison in the pipeline can return a nonzero status as its result."

    shown = failed or nonzero
    summary = ", ".join(f"stage {index} (exit {stage.status})" for index, stage in shown[:8])
    if len(shown) > 8:
        summary += f" and {len(shown) - 8} more"
    status_reason = (
        "With pipefail enabled, the pipeline returns the rightmost nonzero stage status."
        if pipeline.pipefail else "The shell reports the final stage's status as the pipeline exit status."
    )
    return Diagnosis(
        error_type=lead,
        summary=f"Pipeline exit {pipeline.exit_status}. Nonzero status in {summary}.",
        root_cause=cause,
        solution=solution,
        why=status_reason,
        confidence="medium" if failed or broken_pipe else "high",
    )


def diagnose_local(failure: Failure) -> Diagnosis:
    if failure.pipeline is not None and failure.pipeline.has_statuses and failure.pipeline.should_diagnose:
        return diagnose_pipeline(failure, failure.pipeline)
    if failure.git and (git_diagnosis := diagnose_git(failure.git)):
        return git_diagnosis
    streams = (failure.stderr or "", failure.stdout or "", failure.terminal_output or "")
    if name := missing_module(failure):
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
