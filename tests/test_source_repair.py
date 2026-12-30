import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
import typer

from faultline import cli, shell
from faultline.backends import HOSTED_ENDPOINT
from faultline.backends.ollama import installed_model
from faultline.config import Settings, load_settings
from faultline.context import inspect_error
from faultline.context import env_inspector
from faultline.core import Failure, diagnose_local, ground_failure, preview_text, redact
from faultline.editor import backup_manager
from faultline.editor.backup_manager import apply_patch, undo
from faultline.editor.contract import CodePatch
from faultline.editor.diff_engine import preview_patch
from faultline.llm import InferenceError, OpenAICompatible
from faultline.runner.watcher import watch


@pytest.fixture
def project(tmp_path, monkeypatch):
    directory = tmp_path / "test project"
    directory.mkdir()
    (directory / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    monkeypatch.chdir(directory)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    for key in ("OPENROUTER_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "XAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    return directory.resolve()


def proposal(file="app.py", *, start=2, end=2, replacement=None):
    return CodePatch(
        plain_explanation="Use the correct input.", target_file=file, start_line=start, end_line=end,
        replacement_lines=replacement if replacement is not None else ["\treturn 3"], confidence="high",
    )


@pytest.mark.parametrize(("file", "message"), [
    ("app.py", '  File "/usr/lib/python3.12/base.py", line 7, in f\n  File "{file}", line 2, in run'),
    ("app.mjs", "    at handler ({file}:2:3)"),
    ("app.cpp", "{file}:2:3: error: expected expression"),
    ("app.rs", "  --> {file}:2:3"),
    ("app.go", "    {file}:2 +0x10"),
])
def test_trace_frames_and_source_window(project, file, message):
    path = project / file
    path.write_text("first\n" + "\n".join(str(i) for i in range(30)) + "\n", encoding="utf-8")
    evidence, window = inspect_error(message.format(file=path), None, redact)
    assert window is not None and window.path == path and window.line == 2
    assert evidence["source"]["file"] == file
    assert (window.first, window.last) == (1, 17)


def test_grounding_filters_external_binary_and_secret_files(project, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("private\n", encoding="utf-8")
    (project / ".env").write_text("SECRET=hidden\n", encoding="utf-8")
    (project / "app.py").write_bytes(b"\0binary")
    output = f'File "{outside}", line 1\nFile ".env", line 1\nFile "app.py", line 1\nFile "missing.py", line 1'
    assert inspect_error(output, None, redact) == (None, None)


def test_api_preview_matches_redacted_source(project):
    sample = project / "app.py"
    sample.write_text('password = "private-value"\nraise RuntimeError()\n', encoding="utf-8")
    failure = Failure(stderr='File "app.py", line 2\n/home/private-user/code\npostgres://name:key@host/db')
    context, window = ground_failure(failure, allow_patch=True)
    assert window.protected_lines == {1}
    dump = json.dumps(context.payload())
    preview = preview_text(context, "test", "https://api.example.invalid", "test").plain
    for token in ("private-value", "private-user", "name:key"):
        assert token not in dump + preview
    assert "app.py:2" in preview and context.grounding["patch_review"]
    with pytest.raises(ValueError, match="redacted"):
        preview_patch(window, proposal(start=1, end=1, replacement=["pass"]))


def test_grounding_uses_installed_package_versions(project):
    virtual = project / ".venv"
    bin_dir = virtual / ("Scripts" if os.name == "nt" else "bin")
    bin_dir.mkdir(parents=True)
    executable = bin_dir / ("python.exe" if os.name == "nt" else "python")
    executable.write_bytes(b"test executable metadata")
    executable.chmod(0o700)
    (virtual / "pyvenv.cfg").write_text("version = 3.12.0\n", encoding="utf-8")
    site = virtual / ("Lib" if os.name == "nt" else "lib/python3.12") / "site-packages"
    metadata = site / "requests-2.32.0.dist-info"
    metadata.mkdir(parents=True)
    (metadata / "METADATA").write_text("Name: requests\nVersion: 2.32.0\n", encoding="utf-8")
    python = env_inspector.versions([str(executable)], project, project, "No module named 'requests'", None)
    assert python["Python"] == "Python 3.12.0"
    assert python["Python package requests"] == "2.32.0"
    (project / "package.json").write_text('{"dependencies":{"express":"^5.0.0"}}', encoding="utf-8")
    package = project / "node_modules" / "express"
    package.mkdir(parents=True)
    (package / "package.json").write_text('{"version":"5.1.2"}', encoding="utf-8")
    js = env_inspector.versions(None, project, project, "", project / "app.js")
    assert js["JavaScript package express"] == "5.1.2"


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX executable script")
@pytest.mark.parametrize("name", ["python", "node"])
def test_grounding_does_not_run_the_failed_executable(project, name):
    executable = project / name
    executable.write_text("#!/bin/sh\nprintf x >> invocations\nexit 1\n", encoding="utf-8")
    executable.chmod(0o700)
    launcher = Path(sys.executable).with_name("faultline")
    result = subprocess.run([str(launcher), "run", "--local", "--", str(executable)],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 1, result.stderr
    assert (project / "invocations").read_text() == "x"


def test_patch_preserves_utf8_bom_crlf_and_undo(project):
    sample = project / "app.py"
    original = b"\xef\xbb\xbfdef run():\r\n\treturn 2\r\n"
    sample.write_bytes(original)
    _, window = inspect_error('File "app.py", line 2', None, redact)
    reviewed = preview_patch(window, proposal())
    assert sample.read_bytes() == original
    assert "-\treturn 2" in reviewed.diff and "+\treturn 3" in reviewed.diff
    snapshot = apply_patch(reviewed)
    assert snapshot.parent == project / ".faultline" / "backups"
    assert sample.read_bytes() == original.replace(b"2", b"3")
    assert undo(project) == "app.py" and sample.read_bytes() == original
    assert undo(project) is None


@pytest.mark.parametrize("after_write", [False, True])
def test_interrupted_patch_keeps_undo_available(project, monkeypatch, after_write):
    target = project / "app.py"
    original = b"def run():\n\treturn 2\n"
    target.write_bytes(original)
    _, window = inspect_error('File "app.py", line 2', None, redact)
    first = preview_patch(window, proposal())
    apply_patch(first)
    _, window = inspect_error('File "app.py", line 2', None, redact)
    second = preview_patch(window, proposal(replacement=["\treturn 4"]))
    write = backup_manager._write_if_current

    def interrupt(*args):
        if after_write:
            write(*args)
        raise KeyboardInterrupt

    with monkeypatch.context() as interrupted:
        interrupted.setattr(backup_manager, "_write_if_current", interrupt)
        with pytest.raises(KeyboardInterrupt):
            apply_patch(second)

    if after_write:
        assert target.read_bytes() == second.updated
        assert undo(project) == "app.py"
    assert target.read_bytes() == first.updated
    assert undo(project) == "app.py"
    assert target.read_bytes() == original
    assert undo(project) is None


def test_patch_rejects_stale_target_undo_overwrites_and_unsafe_edits(project):
    target = project / "app.py"
    target.write_text("def run():\n\treturn 2\n", encoding="utf-8")
    _, window = inspect_error('File "app.py", line 2', None, redact)
    for bad in (
        proposal("../app.py"), proposal(".env"), proposal(replacement=["    return 1"]),
        proposal(replacement=["\tline"] * 25), proposal(replacement=["\twrong\nline"]),
        proposal(replacement=["\treturn 3\u202e"]),
    ):
        with pytest.raises(ValueError):
            preview_patch(window, bad)
    reviewed = preview_patch(window, proposal())
    target.write_text("user changed the file", encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        apply_patch(reviewed)
    target.write_bytes(reviewed.original)
    apply_patch(reviewed)
    target.write_text("user changed the updated file", encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        undo(project)
    assert target.read_text(encoding="utf-8") == "user changed the updated file"


def test_source_symlinks_never_grant_patch_scope(project, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("outside\n", encoding="utf-8")
    try:
        (project / "linked.py").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks are unavailable")
    assert inspect_error('File "linked.py", line 1', None, redact) == (None, None)


def test_hosted_default_and_offline_discovery(project, monkeypatch):
    settings = load_settings()
    assert settings.target.endpoint == HOSTED_ENDPOINT and not settings.target.key_env
    assert not settings.auto_cloud
    monkeypatch.setenv("OPENROUTER_API_KEY", "example-key")
    assert load_settings().provider == "openrouter"
    statuses = [httpx.Response(429), httpx.Response(200, json={"models": [
        {"model": "m:cloud"}, {"model": "remote", "remote_host": "https://example.invalid"},
        {"model": "local:latest"},
    ]})]
    replies = iter(statuses)

    def transport(request):
        if request.url.host == "127.0.0.1":
            assert request.method == "GET" and request.url.path == "/api/tags"
        else:
            assert "Authorization" not in request.headers
            assert json.loads(request.content)["model"] == "faultline"
        return next(replies)

    mocked = httpx.MockTransport(transport)
    with pytest.raises(InferenceError, match="rate limit"):
        OpenAICompatible(settings.model_copy(update={"model": "previous-provider-model"}), mocked).diagnose(Failure())
    assert installed_model(settings.offline_endpoint, mocked) == "local:latest"


def test_watcher_restarts_only_after_approved_apply(project, monkeypatch, capsys):
    target = project / "app.py"
    target.write_text("def run():\n\treturn bad\nprint(run())\n", encoding="utf-8")
    monkeypatch.setattr(cli, "resolve_settings", lambda: Settings(history_limit=0))
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(cli, "choice", lambda: "a")
    monkeypatch.setattr(cli, "collect_git_context", lambda *args, **kwargs: None)

    def diagnosis(failure, *args, **kwargs):
        assert failure.grounding["source"]["line"] == 2
        return diagnose_local(failure).model_copy(update={"patch": proposal()}), "Test", ""

    monkeypatch.setattr(cli, "analyze", diagnosis)
    execution_count = []

    def execute(argv, **kwargs):
        assert argv == [sys.executable, "app.py"]
        execution_count.append(argv)
        if len(execution_count) == 1:
            assert "\treturn bad" in target.read_text(encoding="utf-8")
            return 1, "", 'File "app.py", line 2, in run\nNameError: bad'
        assert "\treturn 3" in target.read_text(encoding="utf-8")
        return 0, "", ""

    monkeypatch.setattr(shell, "execute", execute)
    with pytest.raises(typer.Exit) as result:
        cli.watch([sys.executable, "app.py"], None)
    assert result.value.exit_code == 0 and len(execution_count) == 2
    assert "Applied patch" in capsys.readouterr().err


def test_watcher_skip_does_not_reexecute():
    invocations = []
    assert watch(lambda: (invocations.append(1) or 3, "", ""), lambda *_: False) == 3
    assert invocations == [1]


def test_powershell_profile_preserves_existing_unicode(project):
    profile = project / "custom profile.ps1"
    profile.write_bytes("Write-Host 'café'\r\n".encode("utf-16"))
    shell.install("powershell", profile, executable="C:/Program Files/Faultline/faultline.exe")
    saved = profile.read_bytes()
    shell.install("powershell", profile, executable="C:/Program Files/Faultline/faultline.exe")
    assert profile.read_bytes() == saved
    assert "Write-Host 'café'\r\n" in saved.decode("utf-16")


@pytest.mark.skipif(os.name != "nt", reason="uses native Windows command status")
@pytest.mark.parametrize("name", ["pwsh", "powershell.exe"])
def test_powershell_shortcut_keeps_format_list_and_native_status(project, name):
    executable = shutil.which(name)
    if not executable:
        pytest.skip("PowerShell is not available")
    profile = project / "test.ps1"
    shell.install("powershell", profile, executable="FaultlineProbe")
    quoted = str(profile).replace("'", "''")
    command = (
        "function global:FaultlineProbe { Write-Output ('ARGS=' + ($args -join ',')); "
        "Write-Output ('BODY=' + ($input -join '')); $global:LASTEXITCODE = 0 }; "
        f". '{quoted}'; "
        "$now = [datetime]::Now; "
        "Add-History -InputObject ([pscustomobject]@{Id=1; CommandLine='cmd.exe /c exit 19'; "
        "ExecutionStatus='Completed'; StartExecutionTime=$now; EndExecutionTime=$now}); "
        "Write-Output ('FL=' + (Get-Alias fl).Definition); "
        "& cmd.exe /d /c 'exit 19'; wtf; Write-Output ('LAST=' + $LASTEXITCODE)"
    )
    result = subprocess.run([executable, "-NoProfile", "-Command", command],
                            capture_output=True, text=True, timeout=12)
    assert result.returncode == 0, result.stderr
    assert "FL=Format-List" in result.stdout
    assert "ARGS=_hook,19,--manual,--record" in result.stdout
    assert "cmd.exe /c exit 19" in result.stdout and "LAST=19" in result.stdout
