import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from time import monotonic

import httpx
import pytest
from typer.testing import CliRunner

from faultline import cli, fixes, llm, memory, shell, storage
from faultline.config import Settings, config_path
from faultline.core import Failure, diagnose_local
from faultline.git_context import GitContext
from faultline.llm import OpenAICompatible


MISSING = "ModuleNotFoundError: No module named 'requests'"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    config_path().parent.mkdir(parents=True)
    config_path().write_text('provider = "local"\n', encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    monkeypatch.chdir(project)
    return project


@pytest.fixture
def original(isolated, monkeypatch):
    launcher = isolated / ".venv" / ("Scripts" if os.name == "nt" else "bin")
    launcher.mkdir(parents=True)
    executable = launcher / ("python.exe" if os.name == "nt" else "python")
    executable.write_bytes(b"stable interpreter metadata")
    (launcher.parent / "pyvenv.cfg").write_text("include-system-site-packages = false\n", encoding="utf-8")
    monkeypatch.setattr(fixes, "_elevated", lambda: False)
    monkeypatch.setattr(memory.shutil, "which", lambda *args, **kwargs: str(executable))
    return fixes.Invocation.capture([str(executable), "-c", "import requests"], interactive_input=True)


def save(failure, *, key=None, limit=50):
    diagnosis = diagnose_local(failure)
    return storage.save(diagnosis, failure.status, "Local rules", limit, "", memory=key or memory.identify(failure))


def test_initializes_and_stores_required_fields_without_raw_output():
    assert not storage._path().exists()
    assert storage.memory_counts() == (0, 0, 0, 0)
    assert storage.memory_records(5) == []
    assert not storage._path().exists()
    failure = Failure(command="cat input.csv", status=1, stderr="FileNotFoundError: input.csv")
    first = save(failure)
    second = save(failure)
    assert first and second and first != second
    row = storage.memory_records(2)[0]
    assert row.id == second
    assert len(row.signature) == len(row.project_id) == 64
    assert row.timestamp.endswith("+00:00")
    assert row.category == "File not found"
    assert row.command == "cat [REDACTED]"
    assert json.loads(row.context)["status"] == 1
    assert row.summary and row.resolution
    assert row.fix_accepted is row.fix_succeeded is None
    assert storage.memory_counts() == (2, 1, 0, 0)
    assert b"FileNotFoundError: input.csv" not in storage._path().read_bytes()


def test_migrates_existing_history_in_place():
    path = storage._path()
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""
            CREATE TABLE diagnoses (id INTEGER PRIMARY KEY, timestamp TEXT NOT NULL, status INTEGER,
                provider TEXT NOT NULL, confidence TEXT NOT NULL, summary TEXT NOT NULL)
        """)
        db.execute("INSERT INTO diagnoses VALUES (1, '2026-12-10', 1, 'Local rules', 'high', 'Old diagnosis')")
    save(Failure(stderr=MISSING))
    assert [row[-1] for row in storage.recent(5)] == ["Python could not import requests.", "Old diagnosis"]
    assert storage.memory_counts() == (1, 1, 0, 0)


def test_signature_normalizes_transient_log_details():
    one = Failure(command="build", status=2, stderr="2026-12-10T01:02:03Z error: compilation failed at /tmp/a.py line 3 pid=9")
    two = Failure(command="build", status=2, stderr="2026-12-11T08:10:01Z error: compilation failed at /tmp/b.py line 42 pid=561")
    assert memory.identify(one).signature == memory.identify(two).signature
    assert memory.identify(Failure(stderr=MISSING)).signature != memory.identify(
        Failure(stderr=MISSING.replace("requests", "numpy"))
    ).signature
    assert not memory.identify(Failure(command="build", status=1)).matchable


def test_match_checks_project_exact_command_and_python_environment(original, tmp_path, monkeypatch):
    failure = Failure(command=shell.format_command(list(original.argv)), status=1, stderr=MISSING)
    key = memory.identify(failure, argv=list(original.argv))
    previous = save(failure, key=key)
    storage.record_fix(previous, True, True, "Install requests in the original virtual environment.")
    current = replace(failure, stderr=f"Traceback (most recent call last):\n{MISSING}")
    assert storage.match(memory.identify(current, argv=list(original.argv))).id == previous
    other_project = tmp_path / "different project"
    other_project.mkdir()
    assert storage.match(memory.identify(current, argv=list(original.argv), cwd=other_project)) is None
    assert storage.match(memory.identify(replace(current, command="python other.py"))) is None
    monkeypatch.setenv("PYTHONPATH", "different-import-roots")
    assert storage.match(memory.identify(current, argv=list(original.argv))) is None


def test_newer_unsuccessful_fix_wins_over_old_success():
    failure = Failure(stderr=MISSING)
    key = memory.identify(failure)
    first = save(failure, key=key)
    storage.record_fix(first, True, True, "Install requests.")
    second = save(failure, key=key)
    storage.record_fix(second, True, False, "Install requests.")
    save(failure, key=key)
    match = storage.match(key)
    assert match.id == second
    assert match.fix_succeeded is False
    assert "unsuccessful" in match.recalled()


def test_git_branch_state_is_scoped_without_saving_the_branch_name():
    git = GitContext(operation="push", in_repository=True, branch="private-topic", issue="no_upstream")
    failure = Failure(command="git push", status=128, git=git)
    save(failure)
    assert storage.match(memory.identify(failure)) is not None
    assert storage.match(memory.identify(replace(failure, git=replace(git, branch="different-topic")))) is None
    assert b"private-topic" not in storage._path().read_bytes()


@pytest.mark.parametrize(("answers", "runs", "acceptance", "success"), [
    ((True, True), [shell.CapturedRun(0), shell.CapturedRun(0, "found"), shell.CapturedRun(0)], True, True),
    ((True,), [shell.CapturedRun(2)], True, False),
    ((True, True), [shell.CapturedRun(0), shell.CapturedRun(0, "found"), shell.CapturedRun(1, stderr=MISSING)], True, False),
    ((True, False), [shell.CapturedRun(0), shell.CapturedRun(0, "found")], True, None),
    ((False,), [], False, None),
])
def test_fix_workflow_saves_distinct_outcomes(original, monkeypatch, answers, runs, acceptance, success):
    monkeypatch.setattr(cli.Invocation, "capture", lambda *args, **kwargs: original)
    monkeypatch.setattr(shell, "execute", lambda *args, **kwargs: (1, "", MISSING))
    answers = iter(answers)
    monkeypatch.setattr(cli, "_read_confirmation", lambda *args, **kwargs: next(answers))
    runs = iter(runs)

    def execute(*args, **kwargs):
        assert storage.memory_records(1)[0].fix_accepted is True
        return next(runs)

    monkeypatch.setattr(shell, "execute_quietly", execute)
    result = CliRunner().invoke(cli.app, ["run", "--verify", "--local", "--", *original.argv])
    assert result.exit_code == 1 and result.exception.__class__ is SystemExit, result.output
    row = storage.memory_records(1)[0]
    assert row.fix_accepted is acceptance
    assert row.fix_succeeded is success
    assert bool(row.applied_fix) is acceptance


def test_secrets_and_unlabeled_arguments_are_redacted_before_writing(monkeypatch):
    monkeypatch.setenv("MY_API_KEY", "private-environment-value")
    args = ["deploy", "--password", "short-secret", "opaque-argument-123", "--token=another-secret"]
    failure = Failure(shell.format_command(args), 4, stderr="fatal: deployment failed").prepared()
    key = memory.identify(failure, argv=args)
    diagnosis = diagnose_local(failure).model_copy(update={
        "summary": "Run failed for opaque-argument-123 in /home/margot/work.",
        "solution": "Check password=short-secret, private-environment-value, hidden-session-key, "
                    "lara.private@example.invalid, and https://person:credentials@example.invalid/private.",
    })
    storage.save(diagnosis, 4, "Test", 50, "", secret="hidden-session-key", memory=key)
    database = storage._path().read_bytes()
    for secret in (
        "opaque-argument-123", "short-secret", "another-secret", "private-environment-value",
        "hidden-session-key", "credentials", "margot", "lara.private",
    ):
        assert secret.encode() not in database
    row = storage.memory_records(1)[0]
    assert "--password [REDACTED]" in row.command
    assert "[REDACTED]" in row.summary and "[HOME]" in row.summary


def test_recall_stays_local_even_during_model_inference(monkeypatch):
    failure = Failure(stderr=MISSING).prepared()
    previous = diagnose_local(failure).model_copy(update={
        "summary": "Private previous diagnosis marker.", "solution": "Private previous resolution marker.",
    })
    storage.save(previous, None, "Test", 50, "", memory=memory.identify(failure))
    settings = Settings(provider="openai-compatible", model="test", endpoint="https://provider.invalid/chat/completions")
    monkeypatch.setattr(cli, "resolve_settings", lambda: settings)

    def inference(request):
        assert b"Private previous" not in request.content
        payload = json.loads(json.loads(request.content)["messages"][1]["content"])
        assert "memory" not in payload
        return httpx.Response(200, json={"choices": [{"message": {
            "content": diagnose_local(failure).model_dump_json(),
        }}]})

    monkeypatch.setattr(llm, "OpenAICompatible", lambda config: OpenAICompatible(config, httpx.MockTransport(inference)))
    result = CliRunner().invoke(cli.app, ["diagnose", "--cloud", MISSING])
    assert result.exit_code == 0, result.output
    assert "Private previous diagnosis marker." in result.output
    assert "Provider: Cloud LLM" in result.output


def test_repeated_errors_across_processes(isolated):
    command = [sys.executable, "-m", "faultline", "diagnose", "--local", MISSING]
    results = [subprocess.run(command, cwd=isolated, capture_output=True, text=True, timeout=10) for _ in range(2)]
    assert all(result.returncode == 0 for result in results)
    assert "previously diagnosed" not in results[0].stderr
    assert "previously diagnosed" in results[1].stderr
    assert storage.memory_counts() == (2, 1, 0, 0)


def test_corruption_does_not_block_diagnosis_and_explicit_clear_recovers():
    path = storage._path()
    path.parent.mkdir(parents=True)
    path.write_bytes(b"corrupted SQLite contents")
    runner = CliRunner()
    result = runner.invoke(cli.app, ["diagnose", "--local", MISSING])
    assert result.exit_code == 0
    assert "Memory is unreadable" in result.output and "Python could not import requests" in result.output
    assert path.read_bytes() == b"corrupted SQLite contents"
    result = runner.invoke(cli.app, ["memory", "clear", "--yes"])
    assert result.exit_code == 0, result.output
    assert path.stat().st_size == 0
    assert runner.invoke(cli.app, ["diagnose", "--local", MISSING]).exit_code == 0
    assert storage.memory_counts() == (1, 1, 0, 0)


def test_database_contention_has_short_wait_and_keeps_diagnosis():
    save(Failure(stderr=MISSING))
    with closing(sqlite3.connect(storage._path())) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        start = monotonic()
        diagnosis = CliRunner().invoke(cli.app, ["diagnose", "--local", MISSING])
        assert monotonic() - start < 2
        assert diagnosis.exit_code == 0 and "Error Memory is busy" in diagnosis.output
        assert "Python could not import requests" in diagnosis.output
    assert storage.memory_counts() == (1, 1, 0, 0)


def test_concurrent_writes_have_unique_ids():
    failure = Failure(stderr=MISSING)
    key = memory.identify(failure)
    with ThreadPoolExecutor(max_workers=4) as workers:
        identifiers = list(workers.map(lambda _: save(failure, key=key), range(8)))
    assert len(set(identifiers)) == storage.memory_counts()[0] == 8


def test_memory_commands_search_and_clear_shared_history():
    failure = Failure(command="python", stderr=MISSING)
    error_id = save(failure)
    storage.record_fix(error_id, True, True, "Install requests.")
    runner = CliRunner()
    overview = runner.invoke(cli.app, ["memory"])
    assert overview.exit_code == 0 and "Verified fixes 1" in overview.output
    queried = runner.invoke(cli.app, ["memory", "search", error_id[:8]])
    assert queried.exit_code == 0 and "Install requests." in queried.output
    assert "No matching errors" in runner.invoke(cli.app, ["memory", "search", "%"]).output
    assert runner.invoke(cli.app, ["memory", "clear"]).exit_code == 0
    assert storage.memory_counts()[0] == 1
    assert runner.invoke(cli.app, ["memory", "clear", "--yes"]).exit_code == 0
    assert storage.memory_counts() == (0, 0, 0, 0)
    assert storage.recent(5) == []
