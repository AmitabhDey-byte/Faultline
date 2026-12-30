import os
import re
import shlex
import sys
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
        ("Suggested solution", result.solution), ("Why it should work / how to check", result.why),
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

# Import names are not necessarily distribution names. Only suggest installation
# commands for known mappings; the executable-fix allowlist remains independent.
_PYTHON_PACKAGES = {
    "bs4": "beautifulsoup4", "cv2": "opencv-python", "dotenv": "python-dotenv",
    "flask": "Flask", "django": "Django", "fastapi": "fastapi", "httpx": "httpx",
    "matplotlib": "matplotlib", "numpy": "numpy", "pandas": "pandas", "PIL": "Pillow",
    "psycopg": "psycopg", "pydantic": "pydantic", "pytest": "pytest", "requests": "requests",
    "rich": "rich", "scipy": "scipy", "sklearn": "scikit-learn", "sqlalchemy": "SQLAlchemy",
    "torch": "torch", "transformers": "transformers", "typer": "typer", "uvicorn": "uvicorn",
    "yaml": "PyYAML",
}
_PYTHON_COMMAND = re.compile(r"(?:python(?:3(?:\.\d+)?)?|py)(?:\.exe)?\Z", re.I)
_NODE_PACKAGE = re.compile(r"""Cannot find (?:module|package) ['"]([^'"\r\n]{1,150})['"]""")
_PORT = re.compile(r"(?:port\s+|(?:127\.0\.0\.1|0\.0\.0\.0|::):)(\d{1,5})(?!\d)", re.I)
_MISSING_PATH = re.compile(r"""(?:No such file or directory|cannot find the (?:file|path) specified):\s*['"]([^'"\r\n]{1,220})['"]""", re.I)


def _command_head(command: str) -> str:
    try:
        words = shlex.split(command, posix=sys.platform != "win32")
    except ValueError:
        return ""
    if not words:
        return ""
    return words[0].strip("'\"")


def _python_command(failure: Failure) -> str:
    head = _command_head(failure.command)
    name = re.split(r"[/\\]", head)[-1]
    if _PYTHON_COMMAND.fullmatch(name) and re.fullmatch(r"[a-zA-Z0-9_./\\:-]{1,140}", head):
        return head
    if _PYTHON_COMMAND.fullmatch(name):
        # An absolute interpreter may have been redacted. Refer to it in prose
        # instead of presenting an unusable or unsafe shell command.
        return name
    return "python" if sys.platform == "win32" else "python3"


def _source_location(failure: Failure) -> str:
    source = (failure.grounding or {}).get("source")
    if source:
        return f"Open {source['file'][:160]}:{source['line']}. "
    return ""


def _python_import_advice(failure: Failure, name: str) -> Diagnosis:
    module = name.partition(".")[0]
    python = _python_command(failure)
    location = _source_location(failure)
    distribution = _PYTHON_PACKAGES.get(module)
    runtime = (failure.grounding or {}).get("versions", {})
    installed = distribution and any(
        key.casefold() == f"Python package {distribution}".casefold() for key in runtime
    )
    if "." in name or module in sys.stdlib_module_names or installed:
        solution = (
            f"{location}Check the import spelling and whether a project file shadows {module}. "
            f"Run {python} -c \"import sys; print(sys.executable)\" with the interpreter used by the failed command. "
            "Check the package version and import layout before changing dependencies."
        )
        cause = "Python could not resolve the named import. An incorrect submodule, interpreter, or import path may be involved."
    elif distribution:
        solution = (
            f"Use the same Python interpreter or active virtual environment as the failed command.\n"
            f"1. {python} -m pip show {distribution}\n"
            f"2. If missing, install the project's declared dependencies or run:\n{python} -m pip install {distribution}\n"
            f"3. Verify with {python} -c \"import {module}\"."
        )
        cause = f"The interpreter could not find {name} on its import path."
    else:
        solution = (
            f"{location}Check whether {module} is a project module and whether you launched from the project root. "
            "If it is a third-party dependency, find its distribution in requirements.txt or pyproject.toml. "
            f"Install the declared dependencies with the same {python} interpreter, then retry the import."
        )
        cause = f"The interpreter could not resolve {name}. The import could be local or provided by a third-party distribution."
    return Diagnosis(
        error_type="Python import error", summary=f"Python could not import {name}.",
        root_cause=cause, solution=solution,
        why="Using the original interpreter and resolving the actual import makes the module available to the script.",
        confidence="high",
    )


def _focused_diagnosis(
    failure: Failure, output: str, kind: str, cause: str, solution: str, verification: str,
    *, confidence: Literal["medium", "high"] = "high",
) -> Diagnosis:
    return Diagnosis(
        error_type=kind, summary=output.strip()[:240] or kind, root_cause=cause,
        solution=_source_location(failure) + solution, why=verification, confidence=confidence,
    )


# Match specific failure signatures before broad permission, path and exit-code
# patterns. Each rule gives the user a concrete correction and a way to check it.
_ACTIONABLE_ERRORS = (
    (r"externally-managed-environment", "Python environment is externally managed",
     "The system Python is managed by the operating system.",
     "Create a project virtual environment with python3 -m venv .venv. Activate it with source .venv/bin/activate on Bash/Zsh or .venv\\Scripts\\Activate.ps1 on PowerShell. Install the project's dependencies there using python -m pip install -r requirements.txt if that file exists.",
     "Run python -m pip --version in the activated environment and confirm its path is inside .venv. Retry the original operation."),
    (r"npm ERR!.*ERESOLVE|npm error.*ERESOLVE|ERESOLVE unable to resolve dependency tree", "npm peer dependency conflict",
     "npm could not find a set of package versions satisfying the reported peer constraints.",
     "Read the 'Found' and 'Could not resolve dependency' lines. Run npm ls to inspect the installed tree. Choose a version of the conflicting dependency whose peer range matches the project and update package.json, then run npm install.",
     "npm ls should report a compatible dependency tree and the original install or build should succeed."),
    (r"error (?:ENOSPC|28):|No space left on device|There is not enough space on the disk", "Storage exhausted",
     "The operation ran out of disk space or filesystem capacity.",
     "Check free space on the affected drive with df -h on Linux or Get-PSDrive -PSProvider FileSystem on PowerShell. On Linux also check df -i for exhausted inodes. Review large files or build caches and free space you can safely reclaim.",
     "Confirm sufficient free space on the affected filesystem before retrying."),
    (r"certificate verify failed|CERTIFICATE_VERIFY_FAILED|unable to verify the first certificate|self.signed certificate in certificate chain", "TLS certificate verification failed",
     "The client could not validate the server certificate against its trusted CA certificates.",
     "Check the system clock and the server hostname. If your organization uses a TLS-inspecting proxy, configure its approved CA certificate for the failing tool. Update the trusted certificate bundle through your normal package manager.",
     "Retry the same HTTPS request with certificate verification enabled."),
    (r"Temporary failure in name resolution|Could not resolve host|\bENOTFOUND\b|\bEAI_AGAIN\b|Name or service not known", "DNS resolution failed",
     "The client could not resolve the destination hostname.",
     "Check the hostname printed by the error with nslookup or Resolve-DnsName on PowerShell. If it is correct, check your network, VPN and DNS configuration before retrying.",
     "The hostname should resolve to the expected server address.",),
    (r"\bECONNREFUSED\b|ConnectionRefusedError:|Connection refused", "Connection refused",
     "The target rejected a connection. A service may be stopped, listening on another address or port, or blocked by a local policy.",
     "Check the host and port in the failed command. On Linux run ss -ltn to list listening TCP sockets. On PowerShell run Get-NetTCPConnection -State Listen. Start the intended service or correct the configured address and port.",
     "The expected service should listen on that address and accept the original connection."),
    (r"\bEADDRINUSE\b|Address already in use|Only one usage of each socket address", "Port already in use",
     "Another socket is already using the address and port requested by the server.",
     "Identify the listening process with ss -ltnp on Linux or Get-NetTCPConnection -State Listen on PowerShell. Stop it through its normal shutdown command if you own it, or configure the new server to use a free port.",
     "Confirm the chosen port is available, then start the server and check its listening address."),
    (r"\b(?:IndentationError|TabError):", "Python indentation error",
     "The parser encountered an indentation level or mixture of tabs and spaces it could not interpret.",
     "Align the reported statement with its intended enclosing block. Convert the affected block to consistent indentation. If it follows if, for, while, def, class or try, indent the body one level.",
     "Run the original Python command again and confirm the indentation error disappears."),
    (r"\bSyntaxError:", "Syntax error",
     "The parser cannot interpret the reported line or the preceding incomplete expression.",
     "Use the caret and surrounding source to locate the unexpected token. Check unmatched quotes, parentheses and missing delimiters on the reported and preceding lines. For Python, check that block headers end in a colon.",
     "Parse or compile the corrected file with the same language runtime before rerunning the original command."),
    (r"NameError: name ['\"][^'\"]+['\"] is not defined", "Python name is undefined",
     "The referenced name has no binding in the scope at the point where it is used.",
     "Check the exact name in the traceback for spelling, missing imports and initialization order. Define or import it before the failing expression. If it belongs to another object, use the object's attribute.",
     "Rerun the failing path and confirm the name resolves to the intended value."),
    (r"AttributeError: ['\"]NoneType['\"] object has no attribute", "Unexpected None value",
     "The expression returned None where the code expected an object with attributes.",
     "Trace the assignment or function call that produced None. Check for a missing return statement or unsuccessful lookup. Handle None explicitly if it is allowed, otherwise correct the producer to return the expected object.",
     "Test both the normal value and the missing-value case."),
    (r"TypeError: ['\"]NoneType['\"] object is (?:not subscriptable|not iterable)", "Unexpected None value",
     "A value expected to contain data is None.",
     "Trace the assignment feeding the failing expression. Look for a function without a return value or an unsuccessful lookup. If missing data is valid, handle None before iterating or indexing it. Otherwise correct the producer.",
     "Test a missing value and a normal value separately."),
    (r"TypeError: (?:unsupported operand type|can only concatenate|can't multiply sequence)", "Incompatible Python operand types",
     "The operation received values whose types do not support the requested operator.",
     "Inspect the types of both operands at the reported line with type(). Check whether text from input or a CSV needs parsing as a number. Convert only when the intended type is clear, or change the operation to match the values.",
     "Test the original values and confirm that the expression produces the expected type and result."),
    (r"ValueError: invalid literal for int\(\)", "Invalid integer input",
     "The value passed to int() is not a valid integer representation.",
     "Inspect the input before conversion with repr(). Remove incidental whitespace, validate the expected numeric format, and handle invalid or missing input. If decimal fractions are valid, parse them appropriately instead of calling int() directly.",
     "Test valid numbers, blank input and the invalid value from the error."),
    (r"\bKeyError:", "Python dictionary key missing",
     "The mapping did not contain the key used by the failing expression.",
     "Inspect the key named in KeyError and the available keys in the mapping just before the failing line. Correct the key spelling or normalize the input. Use dict.get only if a missing key is valid and you have an appropriate default.",
     "Test the expected input and an input with the key missing."),
    (r"IndexError: (?:list index out of range|tuple index out of range|string index out of range)", "Python index out of range",
     "The code indexed a sequence outside its valid bounds.",
     "Inspect the index and sequence length before the failing statement. Fix the loop bounds or check for empty input before indexing. Prefer iterating over elements directly when the index is unnecessary.",
     "Test an empty sequence, a single-element sequence and the original input."),
    (r"\bZeroDivisionError:", "Division by zero",
     "The denominator evaluated to zero.",
     "Trace where the denominator is assigned and why zero is possible. Correct invalid input upstream or handle the zero case explicitly before dividing.",
     "Test both zero and nonzero inputs and confirm the intended result."),
    (r"JSONDecodeError:|Unexpected token .* in JSON|JSON\.parse:|Unexpected end of JSON input", "Invalid JSON input",
     "The JSON parser received malformed, truncated, or non-JSON data.",
     "Check whether the input is empty or an HTML/error response. For a file, run python -m json.tool on the actual filename to locate the first syntax error. For HTTP input, check the response status and Content-Type before parsing.",
     "The same input should parse successfully and contain the fields expected by the program."),
)


def _diagnose_specific(failure: Failure, output: str) -> Diagnosis | None:
    if match := _NODE_PACKAGE.search(output):
        package = match[1]
        if re.fullmatch(r"(?:@[\w.-]+/)?[a-zA-Z0-9][\w.-]*", package) and ".." not in package:
            solution = (
                "From the directory containing package.json, inspect whether the dependency is declared. "
                f"Run npm ls {package}. If already declared, restore dependencies using the project's package manager. "
                f"If genuinely missing from an npm project, run npm install {package}."
            )
        else:
            solution = (
                "Check the reported import path relative to the importing file, including casing and required file extension. "
                "For a package subpath, check the package exports and installed version before editing the dependency."
            )
        return _focused_diagnosis(
            failure, f"Cannot find module or package {package}", "JavaScript module resolution error",
            "Node could not resolve the specified import.", solution,
            "Retry the original import or build after restoring the correct module.", confidence="medium",
        )
    for pattern, kind, cause, solution, verification in _ACTIONABLE_ERRORS:
        if match := re.search(pattern, output, re.I):
            line_start = output.rfind("\n", 0, match.start()) + 1
            line_end = output.find("\n", match.end())
            line = output[line_start:line_end if line_end >= 0 else len(output)]
            if kind == "Port already in use" and (port := _PORT.search(line)) and int(port[1]) <= 65535:
                solution = f"Check port {port[1]}. " + solution
            return _focused_diagnosis(failure, line, kind, cause, solution, verification)
    return None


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
        "Run git status and git fetch, then compare git log --left-right --oneline \"HEAD...@{upstream}\". "
        "If the upstream has new commits, integrate them with a merge or your project's agreed rebase workflow. "
        "Resolve conflicts before retrying the push.",
        "Preserving the remote commits lets Git advance the remote branch without discarding history.",
    ),
    "no_upstream": (
        "Git upstream missing",
        "The current local branch has no upstream set for this operation.",
        "Run git branch -vv and git remote. If you intend to publish your current branch, "
        "run git push -u origin HEAD after confirming origin is the correct remote.",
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
        "Run git config --get user.name and git config --get user.email. "
        "If either is missing, set the repository's values with git config user.name \"YOUR NAME\" "
        "and git config user.email \"YOUR EMAIL\" using your actual identity. Retry git commit.",
        "Git needs an identity to attribute a commit.",
    ),
    "nothing_staged": (
        "Git has nothing staged to commit",
        "Git reported that there are no staged changes to record.",
        "Run git status and git diff. Stage only the files you intend to commit using git add with their paths. "
        "Review git diff --cached, then retry git commit.",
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
            if len(failed) == 1:
                stage = failed[0][1]
                detail = diagnose_local(replace(failure, command=stage.command or "", status=stage.status, pipeline=None))
                solution = detail.solution
        elif matches:
            cause = "A search stage reported no matches. A downstream stage may have received empty input."
        else:
            cause = "At least one stage reported an unexpected nonzero status. The shared output may identify its cause."
            if len(failed) == 1:
                detail = diagnose_local(replace(failure, command=failed[0][1].command or "", status=None, pipeline=None))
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
        return _python_import_advice(failure, name[:150])
    output = "\n".join(streams)
    if specific := _diagnose_specific(failure, output):
        return specific
    if failure.status == 127 or re.search(r": (?:command not found|not found)$", output, re.M) or re.search(
        r"is not recognized as the name of a cmdlet|is not recognized as an internal or external command", output, re.I
    ):
        executable = _command_head(failure.command)
        if re.fullmatch(r"[a-zA-Z0-9_.+-]{1,80}", executable):
            lookup = f"Get-Command {executable}" if sys.platform == "win32" else f"command -v {executable}"
            solution = f"Run {lookup}. If it produces no result, install the tool from its official instructions or add its existing bin directory to PATH. Open a new shell and check again."
        else:
            solution = "Identify the executable named in the error and check it with command -v on Bash/Zsh or Get-Command on PowerShell. Correct its spelling, installation or PATH."
        return Diagnosis(
            error_type="Command not found",
            summary="A command could not be found.",
            root_cause="The executable may be missing, misspelled, or outside PATH.",
            solution=solution,
            why="The lookup should return the intended executable path before you retry.",
            confidence="high" if "command not found" in output else "medium",
        )
    if re.search(r"PermissionError:|permission denied", output, re.I) or failure.status == 126:
        return Diagnosis(
            error_type="Access or execution error",
            summary="A file operation or command could not complete.",
            root_cause="The file may lack the needed permissions, or the executable may be unusable.",
            solution=_source_location(failure) + "Inspect the path named in the error using ls -ld on Linux or "
                     "Get-Acl -LiteralPath on PowerShell, followed by the actual path. "
                     "If a script you own needs execution permission on Linux, use chmod u+x on that script. "
                     "For file access, confirm the intended owner and access mode or choose a writable location.",
            why="The failing process must have just the access needed for the intended operation. Retry it as the original user.",
            confidence="medium",
        )
    if re.search(r"FileNotFoundError:|No such file or directory", output, re.I):
        path = _MISSING_PATH.search(output)
        mentioned = f"Inspect the missing path '{path[1]}'. " if path else "Inspect the path identified by the error. "
        current = "Get-Location" if sys.platform == "win32" else "pwd"
        return Diagnosis(
            error_type="File not found",
            summary="A required path could not be found.",
            root_cause="The path may be wrong, relative to a different directory, or missing.",
            solution=_source_location(failure) + mentioned + f"Run {current} to check the working directory. "
                     "If the path is relative, run from the intended directory or correct the path in the command or source. "
                     "If another step supplies this file, run that step first.",
            why="Confirm the expected file exists at the resolved path before retrying the original command.",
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
