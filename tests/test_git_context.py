import json
import os
import shutil
import subprocess
import sys

import httpx
import pytest
from typer.testing import CliRunner

from faultline import git_context
from faultline.cli import app
from faultline.config import Settings
from faultline.core import Failure, diagnose_local, preview_text
from faultline.git_context import collect_git_context
from faultline.llm import OpenAICompatible


def git(cwd, *args, check=True):
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=check, timeout=10,
    )


@pytest.fixture
def repo(tmp_path, monkeypatch):
    if not shutil.which("git"):
        pytest.skip("requires Git")
    for name in os.environ:
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("LC_ALL", "C")
    folder = tmp_path / "test repository"
    folder.mkdir()
    git(folder, "init", "--quiet")
    git(folder, "symbolic-ref", "HEAD", "refs/heads/main")
    git(folder, "config", "user.name", "Faultline test")
    git(folder, "config", "user.email", "local-test@example.invalid")
    git(folder, "config", "core.autocrlf", "false")
    (folder / "notes.txt").write_text("initial\n", encoding="utf-8")
    git(folder, "add", "notes.txt")
    git(folder, "commit", "--quiet", "-m", "Initial")
    return folder


def test_normal_repo(repo):
    ctx = collect_git_context("git status", "", cwd=repo)
    assert ctx.in_repository
    assert ctx.branch == "main"
    assert ctx.detached_head is False
    assert ctx.uncommitted_changes is False
    assert ctx.merge_conflicts is False
    assert ctx.upstream_configured is False


def test_non_git_directory(tmp_path, monkeypatch):
    if not shutil.which("git"):
        pytest.skip("requires Git")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    monkeypatch.chdir(tmp_path)
    ctx = Failure(command="git status", status=128).prepared()
    assert ctx.git.in_repository is False
    assert diagnose_local(ctx).error_type == "Git repository not found"


def test_detached_head_and_git_c(repo, tmp_path, monkeypatch):
    git(repo, "checkout", "--quiet", "--detach")
    monkeypatch.chdir(tmp_path)
    ctx = Failure(command="git -C test-repository push", status=128).prepared(
        argv=["git", "-C", repo.name, "push"],
    )
    assert ctx.git.in_repository
    assert ctx.git.detached_head
    assert ctx.git.branch is None
    assert diagnose_local(ctx).summary == "HEAD is detached."


def test_checkout_blocked_by_changes(repo, monkeypatch):
    git(repo, "checkout", "--quiet", "-b", "other")
    path = repo / "notes.txt"
    path.write_text("other branch\n", encoding="utf-8")
    git(repo, "commit", "--quiet", "-am", "Other")
    git(repo, "checkout", "--quiet", "main")
    path.write_text("local edit\n", encoding="utf-8")
    failure = git(repo, "checkout", "other", check=False)
    assert failure.returncode
    monkeypatch.chdir(repo)
    ctx = Failure(command="git checkout other", stderr=failure.stderr).prepared()
    assert ctx.git.uncommitted_changes
    assert ctx.git.merge_conflicts is False
    assert diagnose_local(ctx).error_type == "Git would overwrite local changes"
    assert path.read_text(encoding="utf-8") == "local edit\n"


def test_merge_conflicts(repo, monkeypatch):
    git(repo, "checkout", "--quiet", "-b", "side")
    path = repo / "notes.txt"
    path.write_text("side\n", encoding="utf-8")
    git(repo, "commit", "--quiet", "-am", "Side")
    git(repo, "checkout", "--quiet", "main")
    path.write_text("main\n", encoding="utf-8")
    git(repo, "commit", "--quiet", "-am", "Main")
    assert git(repo, "merge", "side", check=False).returncode
    monkeypatch.chdir(repo)
    index = repo / ".git" / "index"
    before = index.read_bytes(), index.stat().st_mtime_ns, path.read_bytes()
    ctx = Failure(command="git merge side", status=1).prepared()
    assert ctx.git.merge_conflicts
    assert ctx.git.uncommitted_changes
    assert diagnose_local(ctx).error_type == "Git merge conflicts"
    assert (index.read_bytes(), index.stat().st_mtime_ns, path.read_bytes()) == before


def test_missing_remote(repo, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "config"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "state"))
    ctx = collect_git_context("git push", "", cwd=repo)
    assert ctx.remote_configured is False
    assert ctx.upstream_configured is False
    assert ctx.remote_access == "unknown"
    result = CliRunner().invoke(app, ["run", "--local", "--", "git", "-C", repo.name, "push"])
    assert result.exit_code == 128, result.output
    assert "Git remote missing" in result.output


def test_tracking_counts_and_local_remote(repo, tmp_path):
    remote = tmp_path / "test remote.git"
    git(tmp_path, "clone", "--quiet", "--bare", str(repo), str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "fetch", "--quiet", "origin")
    git(repo, "branch", "--quiet", "--set-upstream-to", "origin/main")
    git(repo, "commit", "--quiet", "--allow-empty", "-m", "Local")
    git(repo, "checkout", "--quiet", "-b", "remote-tip", "origin/main")
    git(repo, "commit", "--quiet", "--allow-empty", "-m", "Remote")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(repo, "checkout", "--quiet", "main")
    ctx = collect_git_context("git push", "", cwd=repo)
    assert ctx.remote_configured
    assert ctx.remote_access == "reachable"
    assert ctx.upstream_configured
    assert (ctx.ahead, ctx.behind) == (1, 1)
    assert "uncommitted_changes" not in ctx.fields()


@pytest.mark.parametrize(("error", "access", "title"), [
    ("fatal: Authentication failed for", "authentication_failed", "Git authentication failed"),
    ("git@host: Permission denied (publickey).", "authentication_failed", "Git authentication failed"),
    ("remote: Write access to repository not granted.", "access_denied", "Git remote access denied"),
    ("fatal: Could not resolve host: example.invalid", "unreachable", "Git remote unreachable"),
    ("remote: Repository not found.", "not_found_or_private", "Git remote not found or private"),
])
def test_remote_errors_are_redacted_and_relevant(repo, monkeypatch, error, access, title):
    monkeypatch.chdir(repo)
    url = "https://name:opaque-auth@example.invalid/opaque-path/repo?x=opaque-query"
    git(repo, "remote", "add", "origin", url)
    failure = Failure(command="git push origin", stderr=f"{error}\nremote URL: '{url}'").prepared()
    assert failure.git.remote_configured
    assert failure.git.remote_access == access
    assert diagnose_local(failure).error_type == title
    preview = preview_text(failure, "Test", "https://provider.invalid", "test").plain
    assert "Git context" in preview
    body = failure.payload()
    assert body["git"]["remote_access"] == access
    assert "branch" not in body["git"]
    assert "opaque-" not in preview + json.dumps(body)
    assert "example.invalid/opaque" not in preview + json.dumps(body)


def test_commit_context(repo, monkeypatch):
    monkeypatch.chdir(repo)
    git(repo, "config", "--unset", "user.email")
    git(repo, "config", "user.useConfigOnly", "true")
    (repo / "new.txt").write_text("new", encoding="utf-8")
    git(repo, "add", "new.txt")
    failure = git(repo, "commit", "-m", "No identity", check=False)
    assert failure.returncode
    ctx = Failure(command="git commit", stderr=failure.stderr).prepared()
    assert ctx.git.staged_changes
    assert ctx.git.author_identity_configured is False
    assert diagnose_local(ctx).error_type == "Git commit identity missing"


def test_git_not_installed(monkeypatch):
    monkeypatch.setattr(git_context.shutil, "which", lambda name: None)
    ctx = Failure(command="git push", status=127, stderr="command not found").prepared()
    assert ctx.git.in_repository is None
    assert diagnose_local(ctx).error_type == "Command not found"


def test_inspection_does_not_run_hooks_filters_or_update_index(repo):
    (repo / ".gitattributes").write_text("notes.txt filter=tripwire\n", encoding="utf-8")
    git(repo, "config", "filter.tripwire.clean", "echo ran > filter-ran")
    git(repo, "config", "filter.tripwire.process", "echo ran > filter-ran")
    git(repo, "config", "filter.tripwire.required", "true")
    git(repo, "config", "core.fsmonitor", "echo ran > fsmonitor-ran")
    (repo / "notes.txt").write_text("changed size\n", encoding="utf-8")
    index = repo / ".git" / "index"
    before = index.read_bytes(), index.stat().st_mtime_ns
    assert collect_git_context("git status", "", cwd=repo).uncommitted_changes
    assert (index.read_bytes(), index.stat().st_mtime_ns) == before
    assert not (repo / "filter-ran").exists()
    assert not (repo / "fsmonitor-ran").exists()
    assert not (repo / ".git" / "index.lock").exists()


def test_llm_receives_only_relevant_git_context(repo, monkeypatch):
    monkeypatch.chdir(repo)
    payloads = []

    def inference(request):
        payloads.append(json.loads(json.loads(request.content)["messages"][1]["content"]))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
            "error_type": "Example", "summary": "Summary", "root_cause": "Cause",
            "solution": "Solution", "why": "Reason", "confidence": "low",
        })}}]})

    provider = OpenAICompatible(
        Settings(provider="offline", model="test"), httpx.MockTransport(inference),
    )
    provider.diagnose(Failure(command="git push", stderr="fatal: no configured push destination").prepared())
    provider.diagnose(Failure(command=f"{sys.executable} train.py", status=1).prepared())
    assert payloads[0]["git"]["in_repository"] is True
    assert payloads[0]["git"]["remote_configured"] is False
    assert "uncommitted_changes" not in payloads[0]["git"]
    assert "git" not in payloads[1]
