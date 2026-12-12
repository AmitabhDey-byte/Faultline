import os
import sys
from dataclasses import replace
from pathlib import Path
from time import monotonic

import pytest
from typer.testing import CliRunner

from faultline import cli, fixes, shell
from faultline.config import Settings
from faultline.core import Failure, diagnose_local


MISSING = "ModuleNotFoundError: No module named 'requests'"


@pytest.fixture
def original(tmp_path, monkeypatch):
    folder = tmp_path / "test project"
    launcher = folder / ".venv" / ("Scripts" if os.name == "nt" else "bin")
    launcher.mkdir(parents=True)
    (launcher.parent / "pyvenv.cfg").write_text("include-system-site-packages = false\n", encoding="utf-8")
    python = launcher / ("python.exe" if os.name == "nt" else "python")
    python.write_bytes(b"fake Python for process mocks")
    monkeypatch.chdir(folder)
    monkeypatch.setattr(fixes.shutil, "which", lambda *args, **kwargs: str(python))
    monkeypatch.setattr(fixes, "_elevated", lambda: False)
    monkeypatch.setenv("PROJECT_SETTING", "value at original launch")
    monkeypatch.setenv("PIP_TARGET", str(folder / "unexpected-target"))
    monkeypatch.setenv("TEST_API_KEY", "fake-provider-secret-123")
    return fixes.Invocation.capture(
        ["python", "-c", "import requests", "two words", "--token", "fake-argument-secret"],
        interactive_input=True,
    )


def flow(monkeypatch, original, runs, *, answers=(True, True), failure=None, diagnosis=None):
    captured = []
    questions = []
    panels = {}
    results = iter(runs)
    replies = iter(answers)
    failure = Failure(status=1, stderr=MISSING) if failure is None else failure
    diagnosis = diagnose_local(failure) if diagnosis is None else diagnosis

    def execute(argv, **kwargs):
        captured.append((argv, kwargs))
        return next(results)

    def approve(question):
        questions.append(question)
        answer = next(replies)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(shell, "execute_quietly", execute)
    fixes.verify_fix(
        original, failure, diagnosis, approve=approve, show=lambda title, text: panels.update({title: text.plain}),
        key_env="TEST_API_KEY",
    )
    return captured, questions, panels


def test_success_preserves_original_and_redacts_output(original, monkeypatch):
    monkeypatch.setenv("PROJECT_SETTING", "value after failure")
    captured, questions, panels = flow(monkeypatch, original, [
        shell.CapturedRun(0, "Installed requests\nAuthorization: Bearer fake-output-secret"),
        shell.CapturedRun(0, "found\n"),
        shell.CapturedRun(0, "Healthy\nfake-provider-secret-123"),
    ])
    assert questions == ["Execute this fix?", "Retry the original command to verify the fix?"]
    installer, settings = captured[0]
    assert installer[0] == original.interpreter
    assert installer[-1] == "requests"
    assert {"--require-virtualenv", "--isolated", "--only-binary=:all:"} <= set(installer)
    assert settings["env"]["PIP_CONFIG_FILE"] == os.devnull
    assert "PIP_TARGET" not in settings["env"]
    assert captured[2][0] == original.argv
    assert captured[2][1]["cwd"] == original.cwd
    assert captured[2][1]["executable"] == original.interpreter
    assert captured[2][1]["env"] == original.env
    assert captured[2][1]["env"]["PROJECT_SETTING"] == "value at original launch"
    assert "Administrator privileges\nNo" in panels["Faultline · Fix review"]
    assert "Exit status 0" in panels["Faultline · Fix command"]
    assert "locate the module" in panels["Faultline · Dependency check"]
    assert "Successful." in panels["Faultline · Verification"]
    combined = "\n".join(panels.values())
    assert not any(secret in combined for secret in (
        "fake-output-secret", "fake-provider-secret-123", "fake-argument-secret",
    ))
    assert "[REDACTED]" in combined


@pytest.mark.parametrize(("run", "result"), [
    (shell.CapturedRun(1, stderr="ERROR: package could not be installed"), "fix command failed"),
    (shell.CapturedRun(1, stderr="ERROR: Temporary failure in name resolution"), "network or TLS error"),
    (shell.CapturedRun(None, outcome="timed_out"), "timed out"),
    (shell.CapturedRun(None, outcome="cancelled"), "cancelled"),
    (shell.CapturedRun(None, outcome="launch_failed"), "could not start"),
])
def test_unsuccessful_fix_stops_before_retry(original, monkeypatch, run, result):
    captured, questions, panels = flow(monkeypatch, original, [run], answers=(True,))
    assert len(captured) == 1
    assert questions == ["Execute this fix?"]
    assert result in panels["Faultline · Verification"]
    assert "Successful." not in panels["Faultline · Verification"]


@pytest.mark.parametrize(("reply", "expected"), [
    (False, "declined"), (None, "requires approval"), (KeyboardInterrupt(), "cancelled"),
])
def test_approval_is_required(original, monkeypatch, reply, expected):
    captured, _, panels = flow(monkeypatch, original, [], answers=(reply,))
    assert captured == []
    assert expected in panels["Faultline · Verification"]


@pytest.mark.parametrize(("interactive_input", "reply"), [(True, False), (False, None)])
def test_install_and_dependency_probe_alone_are_inconclusive(original, monkeypatch, interactive_input, reply):
    captured, questions, panels = flow(
        monkeypatch, replace(original, interactive_input=interactive_input),
        [shell.CapturedRun(0), shell.CapturedRun(0, "found")], answers=(True, reply),
    )
    assert len(captured) == 2
    assert len(questions) == (2 if interactive_input else 1)
    assert "Inconclusive." in panels["Faultline · Verification"]


@pytest.mark.parametrize(("retry", "result", "next_error"), [
    (shell.CapturedRun(1, stderr=MISSING), "still appears", "Python import error"),
    (shell.CapturedRun(7, stderr="FileNotFoundError: invoice.json"), "command still failed", "File not found"),
    (shell.CapturedRun(0, stdout=MISSING), "Inconclusive.", None),
    (shell.CapturedRun(0, output_limited=True), "limited output", None),
    (shell.CapturedRun(None, outcome="timed_out"), "retry timed out", None),
    (shell.CapturedRun(None, outcome="cancelled"), "retry was cancelled", None),
])
def test_retry_reports_actual_result_and_next_diagnosis(original, monkeypatch, retry, result, next_error):
    captured, _, panels = flow(
        monkeypatch, original, [shell.CapturedRun(0), shell.CapturedRun(0, "missing"), retry],
    )
    assert len(captured) == 3
    assert result.lower() in panels["Faultline · Verification"].lower()
    if next_error:
        assert next_error in panels["Faultline · Next diagnosis"]
    else:
        assert "Faultline · Next diagnosis" not in panels


@pytest.mark.parametrize(("args", "admin"), [
    (("sudo", "python", "run.py"), "Yes"),
    (("powershell.exe", "Start-Process", "-Verb", "RunAs", "tool"), "Yes"),
    (("powershell.exe", "Start-Process", "-Verb:RunAs", "tool"), "Yes"),
    (("git", "reset", "--hard"), "No"),
    (("git.exe", "push", "--force-with-lease=main:unused-example"), "No"),
    (("rm", "-rf", "output"), "May be required"),
    (("chmod", "777", "file"), "May be required"),
    (("python", "-m", "pip", "uninstall", "requests"), "May be required"),
    (("npm.cmd", "uninstall", "example"), "May be required"),
])
def test_high_risk_commands_are_review_only(original, monkeypatch, args, admin):
    captured, questions, panels = flow(monkeypatch, replace(original, argv=args), [], answers=())
    assert captured == questions == []
    assert "High" in panels["Faultline · Fix review"]
    assert f"Administrator privileges\n{admin}" in panels["Faultline · Fix review"]


def test_model_text_cannot_create_executable_plan(original, monkeypatch):
    failure = Failure(status=1, stderr="unexpected error")
    diagnosis = diagnose_local(failure).model_copy(update={"solution": "Run sudo rm -rf output."})
    captured, questions, panels = flow(
        monkeypatch, original, [], answers=(), failure=failure, diagnosis=diagnosis,
    )
    assert captured == questions == []
    assert "High" in panels["Faultline · Fix review"]
    assert "Inconclusive." in panels["Faultline · Verification"]


def test_no_install_into_system_or_unrecognized_environment(original):
    assert original.interpreter is not None
    python_home = replace(original, env={**original.env, "PYTHONHOME": "/custom/python"})
    assert fixes.plan_fix(Failure(status=1, stderr=MISSING), python_home) is None
    assert fixes.plan_fix(Failure(status=1, stderr=MISSING.replace("requests", "arbitrary_package")), original) is None


def test_original_interpreter_change_stops_execution(original, monkeypatch):
    def approve(_):
        Path(original.interpreter).write_bytes(b"interpreter file changed after preview")
        return True

    def unexpected(*args, **kwargs):
        pytest.fail("a process was launched after the interpreter changed")

    reports = {}
    monkeypatch.setattr(shell, "execute_quietly", unexpected)
    failure = Failure(status=1, stderr=MISSING)
    fixes.verify_fix(
        original, failure, diagnose_local(failure), approve=approve,
        show=lambda title, text: reports.update({title: text.plain}),
    )
    assert "environment changed" in reports["Faultline · Verification"]


def test_run_verify_integrates_after_diagnosis_and_preserves_exit(original, monkeypatch):
    monkeypatch.setattr(cli, "resolve_settings", lambda: Settings(history_limit=0))

    def fail_original(argv, *, capture, executable):
        assert tuple(argv) == original.argv
        assert capture and executable == original.interpreter
        return 39, "", MISSING

    monkeypatch.setattr(shell, "execute", fail_original)
    monkeypatch.setattr(cli.Invocation, "capture", lambda *args, **kwargs: original)
    approvals = []
    monkeypatch.setattr(cli, "_read_confirmation", lambda question: approvals.append(question) or False)
    result = CliRunner().invoke(cli.app, ["run", "--local", "--verify", "--", *original.argv])
    assert result.exit_code == 39, result.output
    assert result.output.index("Faultline · Analysis") < result.output.index("Faultline · Fix review")
    assert approvals == ["Execute this fix?"]
    assert "Fix declined" in result.output


def test_bounded_executor_captures_without_live_echo(tmp_path, capsys):
    result = shell.execute_quietly(
        (sys.executable, "-c", "import sys; print('x'*20000); print('tail'); print('err', file=sys.stderr)"),
        cwd=tmp_path, env=os.environ.copy(), timeout=10,
    )
    assert result.status == 0
    assert result.stdout == "tail\n" or result.stdout == "tail\r\n"
    assert result.stderr.strip() == "err"
    assert result.output_limited
    assert capsys.readouterr() == ("", "")


def test_bounded_executor_reports_a_real_timeout(tmp_path):
    started = monotonic()
    result = shell.execute_quietly(
        (sys.executable, "-c", "import time; print('started', flush=True); time.sleep(20)"),
        cwd=tmp_path, env=os.environ.copy(), timeout=1,
    )
    assert result.outcome == "timed_out"
    assert result.status is not None
    assert monotonic() - started < 8
