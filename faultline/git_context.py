import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from time import monotonic


_NETWORK_COMMANDS = {"clone", "fetch", "ls-remote", "pull", "push"}
_WORKTREE_COMMANDS = {"am", "checkout", "cherry-pick", "merge", "pull", "rebase", "revert", "switch"}
_ISSUES = (
    ("identity", r"author identity unknown|committer identity unknown|unable to auto-detect email address"),
    ("authentication", r"authentication failed|invalid username or (?:password|token)|"
     r"password authentication is not supported|could not read (?:username|password) for|"
     r"permission denied \(publickey[^)]*\)|\bbad credentials\b|\breturned error: 401\b"),
    ("permission", r"write access to repository not granted|permission to .+ denied to|"
     r"\breturned error: 403\b|protected branch hook declined|not allowed to (?:push|force push)"),
    ("unreachable", r"could not resolve (?:host|hostname)|failed to connect to|"
     r"connection (?:timed out|refused|reset)|no route to host"),
    ("remote_not_found", r"\brepository (?:['\"][^\n]+['\"] )?not found\b"),
    ("diverged", r"non-fast-forward|\(fetch first\)|tip of your current branch is behind"),
    ("no_upstream", r"has no upstream branch|there is no tracking information for the current branch"),
    ("conflicts", r"(?m)^CONFLICT \(|unmerged files|you need to resolve your current index first"),
    ("would_overwrite", r"(?:local changes to the following files|untracked working tree files) would be overwritten"),
    ("no_repository", r"not a git repository"),
    ("no_remote", r"no configured push destination|no remote repository specified|"
     r"does not appear to be a git repository"),
    ("nothing_staged", r"no changes added to commit|nothing to commit"),
    ("detached", r"you are not currently on a branch|you are in 'detached HEAD' state"),
)
# Strip remote addresses before presenting or sending Git command evidence. Git
# URLs can contain secrets in their authority, path, query, or helper arguments.
_REMOTE_URL = re.compile(
    r"""(?i)\b(?:[a-z][a-z0-9+.-]*://|[a-z][a-z0-9+.-]*::|[\w.+%-]+@[\w.\[\]:-]+:)"""
    r"""[^\s<>'"`]*"""
)


def redact_remote_urls(value: str) -> str:
    return _REMOTE_URL.sub("[REDACTED REMOTE URL]", value)


@dataclass(frozen=True)
class GitContext:
    operation: str | None = None
    in_repository: bool | None = None
    branch: str | None = None
    detached_head: bool | None = None
    uncommitted_changes: bool | None = None
    merge_conflicts: bool | None = None
    staged_changes: bool | None = None
    author_identity_configured: bool | None = None
    upstream_configured: bool | None = None
    ahead: int | None = None
    behind: int | None = None
    remote_configured: bool | None = None
    remote_access: str | None = None
    issue: str | None = None

    def fields(self) -> dict[str, str | bool | int]:
        irrelevant = {"branch", "detached_head", "upstream_configured", "ahead", "behind"} if self.issue in {
            "authentication", "permission", "unreachable", "remote_not_found",
        } else set()
        return {name: value for name, value in vars(self).items() if value is not None and name not in irrelevant}


def _command_args(command: str) -> list[str]:
    try:
        args = shlex.split(command, posix=os.name != "nt")
    except ValueError:
        return []
    return [arg.strip('"') for arg in args] if os.name == "nt" else args


def _scope(args: list[str], cwd: Path | None) -> tuple[str | None, Path | None, list[str]]:
    if not args or re.split(r"[/\\]", args[0])[-1].lower() not in {"git", "git.exe"}:
        return None, cwd, []
    index = 1
    while index < len(args) and args[index].startswith("-"):
        option = args[index]
        if option == "-C" and index + 1 < len(args):
            index += 1
            if cwd is not None and args[index]:
                cwd = cwd / args[index]
        elif option in {"-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}:
            index += 1
            # The original command may have used a different repo or config.
            # Do not replay arbitrary options or inspect an unrelated repo.
            cwd = None
        elif option not in {"--no-pager", "--paginate", "-p", "-P", "--no-optional-locks"}:
            cwd = None
        index += 1
    operation = args[index] if index < len(args) else "git"
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", operation):
        operation = "git"
    return operation, cwd, args[index + 1:]


def _issue(evidence: str, operation: str | None) -> str | None:
    for issue, pattern in _ISSUES:
        if not re.search(pattern, evidence, re.I):
            continue
        if operation or issue in {
            "identity", "diverged", "no_upstream", "conflicts", "would_overwrite",
            "no_repository", "no_remote", "detached",
        } or re.search(r"(?m)^(?:fatal:|remote:|error: failed to push)", evidence):
            return issue
    return None


def _status(output: str) -> tuple[dict[str, str], bool, bool, bool]:
    headers: dict[str, str] = {}
    dirty = conflicts = staged = False
    for entry in output.split("\0"):
        if entry.startswith("# "):
            name, _, value = entry[2:].partition(" ")
            headers[name] = value
        elif entry.startswith(("1 ", "2 ", "u ", "? ")):
            dirty = True
            if entry.startswith("u "):
                conflicts = True
            elif entry[0] in "12" and entry[2:3] != ".":
                staged = True
    return headers, dirty, conflicts, staged


def _remote_arg(args: list[str]) -> str | None:
    positional_only = skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        if positional_only:
            return arg
        if arg == "--":
            positional_only = True
            continue
        if arg in {"|", "&&", "||", ";", ">", "<"}:
            return None
        if arg.startswith("--repo="):
            return arg.removeprefix("--repo=")
        if arg == "--repo":
            positional_only = True
        elif arg in {"-o", "--push-option", "--upload-pack", "--receive-pack", "--exec",
                     "--server-option", "--depth", "--deepen", "--shallow-since", "--shallow-exclude",
                     "--filter", "--recurse-submodules-default", "--negotiation-tip", "--refmap"}:
            skip = True
        elif not arg.startswith("-"):
            return arg
    return None


def _git_executable() -> str | None:
    name = "git.exe" if os.name == "nt" else "git"
    # Search absolute PATH entries directly so Windows does not implicitly
    # execute a git.exe found in the repository being inspected.
    for entry in os.get_exec_path():
        directory = Path(entry.strip('"') if os.name == "nt" else entry)
        if directory.is_absolute() and (executable := shutil.which(str(directory / name))):
            return executable
    return None


def collect_git_context(
    command: str, evidence: str, *, argv: list[str] | None = None, cwd: Path | None = None,
) -> GitContext | None:
    """Inspect a failed Git operation without writing to Git or contacting a server."""
    from .shell import external_launch

    args = argv if argv is not None else _command_args(command)
    try:
        directory = cwd if cwd is not None else Path.cwd()
    except OSError:
        directory = None
    operation, directory, git_args = _scope(args, directory)
    issue = _issue(evidence, operation)
    git_output = re.search(r"(?m)^(?:error: failed to push some refs|fatal: unable to access ['\"])", evidence)
    if operation is None and issue is None and not git_output:
        return None
    network = operation in _NETWORK_COMMANDS or bool(git_output) or issue in {
        "authentication", "permission", "unreachable", "remote_not_found",
        "no_remote", "diverged", "no_upstream",
    }
    remote_access = {
        "authentication": "authentication_failed",
        "permission": "access_denied",
        "unreachable": "unreachable",
        "remote_not_found": "not_found_or_private",
        "diverged": "reachable",
    }.get(issue, "unknown") if network else None
    fields = dict(operation=operation, issue=issue, remote_access=remote_access)
    if issue == "no_repository":
        return GitContext(**fields, in_repository=False)
    git = _git_executable()
    if git is None or directory is None:
        return GitContext(**fields)

    with external_launch() as base_env:
        env = {key: value for key, value in (os.environ if base_env is None else base_env).items()
               if not key.upper().startswith(("GIT_TRACE", "GIT_TEST_")) and key.upper() != "GIT_CONFIG"}
        env.update(
            GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="",
            GIT_NO_LAZY_FETCH="1", GIT_TRACE2="0", GIT_TRACE2_EVENT="0", GIT_TRACE2_PERF="0",
            LC_ALL="C", LANGUAGE="C",
        )
        deadline = monotonic() + 2

        def inspect(*arguments: str, environment: dict[str, str] = env) -> subprocess.CompletedProcess[str] | None:
            remaining = deadline - monotonic()
            if remaining <= 0:
                return None
            try:
                return subprocess.run(
                    # Older Git interprets "false" as an executable hook path.
                    [git, "--no-pager", "-c", "core.fsmonitor=", *arguments],
                    cwd=directory, env=environment, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=remaining,
                    encoding="utf-8", errors="replace",
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
            except (OSError, ValueError, subprocess.TimeoutExpired):
                return None

        repo = inspect("rev-parse", "--git-dir", "--is-bare-repository")
        if repo is None or repo.returncode:
            if repo and "not a git repository" in repo.stderr.lower():
                fields["in_repository"] = False
            return GitContext(**fields)
        fields["in_repository"] = True
        bare = repo.stdout.rstrip().endswith("\ntrue")
        config = inspect(
            "config", "--null", "--get-regexp",
            r"^(filter\..*\.(clean|process|required)|branch\..*\.(remote|pushremote|merge)|"
            r"remote\..*\.(url|pushurl)|remote\.pushdefault|url\..*\.(insteadof|pushinsteadof))$",
        )
        settings = {}
        if config and config.returncode == 0:
            for record in config.stdout.split("\0"):
                key, separator, value = record.partition("\n")
                if separator and key.startswith("remote.") and key.endswith((".url", ".pushurl")):
                    settings.setdefault(key, value)
                elif separator:
                    settings[key] = value

        headers: dict[str, str] = {}
        dirty = conflicts = staged = None
        filters = {key.rsplit(".", 1)[0] for key in settings if key.startswith("filter.")}
        if not bare and config and config.returncode in {0, 1} and len(filters) <= 32:
            overrides = [arg for name in sorted(filters) for arg in (
                "-c", f"{name}.clean=", "-c", f"{name}.process=", "-c", f"{name}.required=false",
            )]
            result = inspect(
                "-c", "core.untrackedCache=false", *overrides, "status", "--porcelain=v2", "-z",
                "--branch", "--ahead-behind", "--no-renames", "--ignore-submodules=all",
                "--untracked-files=normal",
            )
            if result and result.returncode == 0:
                headers, dirty, conflicts, staged = _status(result.stdout)
        head = headers.get("branch.head")
        if head is None:
            ref = inspect("symbolic-ref", "--quiet", "--short", "HEAD")
            if ref and ref.returncode in {0, 1}:
                head = ref.stdout.strip() if ref.returncode == 0 else "(detached)"
        branch = head if head and head != "(detached)" else None
        if network or operation in _WORKTREE_COMMANDS | {"commit", "status", "git"} or issue:
            fields.update(branch=branch, detached_head=head == "(detached)" if head is not None else None)
        if operation in _WORKTREE_COMMANDS | {"commit", "status"} or issue in {"conflicts", "would_overwrite"}:
            fields.update(uncommitted_changes=dirty, merge_conflicts=conflicts)
        if operation == "commit" or issue in {"identity", "nothing_staged"}:
            identity = inspect("var", "GIT_AUTHOR_IDENT")
            fields.update(staged_changes=staged, author_identity_configured=(
                identity.returncode == 0 if identity is not None else None
            ))
        if network or operation == "status":
            if branch and config and config.returncode in {0, 1}:
                fields["upstream_configured"] = bool(settings.get(f"branch.{branch}.merge"))
            if counts := re.fullmatch(r"\+(\d+) -(\d+)", headers.get("branch.ab", "")):
                fields.update(ahead=int(counts[1]), behind=int(counts[2]))
        if operation in {"push", "fetch", "pull", "ls-remote"} and config and config.returncode in {0, 1}:
            remotes = {key[7:-4] for key in settings if key.startswith("remote.") and key.endswith(".url")}
            remotes.update(key[7:-8] for key in settings if key.startswith("remote.") and key.endswith(".pushurl"))
            explicit = _remote_arg(git_args)
            tracking = settings.get(f"branch.{branch}.remote") if branch else None
            push_remote = (settings.get(f"branch.{branch}.pushremote") or settings.get("remote.pushdefault")
                           if operation == "push" else None)
            default = "origin" if "origin" in remotes or len(remotes) != 1 else next(iter(remotes))
            remote = explicit or push_remote or tracking or default
            if remote in remotes or remote == ".":
                fields["remote_configured"] = True
            elif explicit is None:
                fields["remote_configured"] = False
            if remote_access == "unknown":
                url = settings.get(f"remote.{remote}.pushurl") if operation == "push" else None
                url = url or settings.get(f"remote.{remote}.url") or explicit
                if remote == ".":
                    fields["remote_access"] = "reachable"
                elif url and not any(key.startswith("url.") for key in settings) and (
                    url.startswith((".", "/", "\\")) or bool(re.match(r"^[A-Za-z]:[/\\]", url))
                ) and "://" not in url and not url.startswith(("//", "\\\\")):
                    local_env = {key: value for key, value in env.items()
                                 if key not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"}}
                    # Use the existing cwd to distinguish an invalid remote path
                    # from failure to launch the inspector itself.
                    local = inspect("-C", url, "rev-parse", "--show-prefix", environment=local_env)
                    if local is not None:
                        fields["remote_access"] = (
                            "reachable" if local.returncode == 0 and not local.stdout.strip() else "unreachable"
                        )
        return GitContext(**fields)
