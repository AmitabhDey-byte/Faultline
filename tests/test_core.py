import tomllib

import pytest
from typer.testing import CliRunner

from faultline.cli import app
from faultline.config import ConfigError, Settings, as_toml, config_path, load_settings, set_setting
from faultline.core import Failure, diagnose_local, redact
from faultline.storage import recent, save


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


@pytest.mark.parametrize(("context", "kind"), [
    (Failure(stderr="ModuleNotFoundError: No module named 'torch'"), "Python import error"),
    (Failure(stdout="FileNotFoundError: gone"), "File not found"),
    (Failure(status=127), "Command not found"),
    (Failure(stderr="bash: a.sh: Permission denied"), "Access or execution error"),
    (Failure(command="python train.py", status=1), "Unclassified failure"),
])
def test_local_error_parsing(context, kind):
    result = diagnose_local(context)
    assert result.error_type == kind
    if kind == "Unclassified failure":
        assert result.confidence == "low"
        assert "Python" not in result.root_cause


def test_manual_diagnosis_from_pipe():
    result = CliRunner().invoke(app, ["diagnose"], input="ModuleNotFoundError: No module named 'torch'\n")
    assert result.exit_code == 0
    assert "-m pip install torch" in result.output


@pytest.mark.parametrize(("failure", "expected"), [
    (Failure(command="python3 app.py", stderr="ModuleNotFoundError: No module named 'requests'"),
     "python3 -m pip install requests"),
    (Failure(command=".venv/bin/python app.py", stderr="ModuleNotFoundError: No module named 'PIL'"),
     ".venv/bin/python -m pip install Pillow"),
    (Failure(stderr="ModuleNotFoundError: No module named 'my_local_module'"), "project module"),
    (Failure(stderr="ModuleNotFoundError: No module named 'os.path.missing'"), "import spelling"),
    (Failure(stderr="Error: Cannot find module '@scope/tool'"), "npm ls @scope/tool"),
    (Failure(stderr="Error: Cannot find module './utils'"), "import path"),
    (Failure(stderr="npm error ERESOLVE unable to resolve dependency tree"), "npm ls"),
    (Failure(stderr="error: externally-managed-environment"), "python3 -m venv .venv"),
    (Failure(stderr="OSError: [Errno 98] Address already in use: port 3000"), "port 3000"),
    (Failure(stderr="ConnectionRefusedError: [Errno 111] Connection refused"), "ss -ltn"),
    (Failure(stderr="curl: (6) Could not resolve host: example.test"), "nslookup"),
    (Failure(stderr="ssl.SSLCertVerificationError: certificate verify failed"), "CA certificate"),
    (Failure(stderr="NameError: name 'invoice' is not defined", grounding={"source": {"file": "app.py", "line": 12}}),
     "app.py:12"),
    (Failure(stderr="IndexError: list index out of range"), "sequence length"),
    (Failure(stderr="FileNotFoundError: [Errno 2] No such file or directory: 'data.csv'"), "data.csv"),
    (Failure(stderr="OSError: [Errno 28] No space left on device"), "df -h"),
])
def test_practical_local_advice(failure, expected):
    result = diagnose_local(failure)
    assert result.error_type != "Unclassified failure"
    assert expected in result.solution
    assert len(result.solution) <= 700


def test_missing_known_submodule_does_not_suggest_reinstall():
    result = diagnose_local(Failure(
        command="python app.py", stderr="ModuleNotFoundError: No module named 'requests.missing'",
        grounding={"versions": {"Python package requests": "2.32.0"}},
    ))
    assert "pip install" not in result.solution
    assert "package version" in result.solution


@pytest.mark.parametrize(("text", "secret"), [
    ("Authorization: Bearer red-me-plain", "red-me-plain"),
    ("""{"api_key": "a fake value with spaces"}""", "a fake value with spaces"),
    ("Password: an unquoted phrase", "an unquoted phrase"),
    ("""app '--password=fake secret phrase'""", "fake secret phrase"),
    ("""app '--password=it'"'"'s a secret phrase'""", "a secret phrase"),
    ("""app --token 'fake token with spaces'""", "fake token with spaces"),
    ("""app --token 'it'"'"'s a secret phrase'""", "a secret phrase"),
    ("PIP_INDEX_URL=https://user:fake-secret@packages.example.org", "fake-secret"),
    ("ghp_ABCDEFGHIJKLM01234567", "ghp_ABCDEFGHIJKLM01234567"),
    ("-----BEGIN PRIVATE KEY-----\nsecret material\n-----END PRIVATE KEY-----", "secret material"),
    ("\x1b[31mAPI_KEY\x1b[0m=fake-api-key", "fake-api-key"),
    ("\x1b]0;fake window secret\x07", "fake window secret"),
])
def test_secret_redaction(text, secret):
    cleaned = redact(text)
    assert secret not in cleaned
    assert "\x1b" not in cleaned


def test_known_credentials_are_masked(monkeypatch):
    monkeypatch.setenv("MY_INFERENCE_ENV", "sensitive-test-value")
    monkeypatch.setenv("DATABASE_PASSWORD", "fake-database-password")
    context = Failure(command="fake-database-password", status=1, stderr="sensitive-test-value")
    safe = context.redacted("MY_INFERENCE_ENV")
    assert safe.command == safe.stderr == "[REDACTED]"
    assert safe.status == 1


@pytest.mark.parametrize(("key", "value"), [
    ("provider", "invalid"),
    ("provider", "openai-compatible"),
    ("timeout", "-1"),
    ("timeout", "nan"),
    ("history_limit", "-1"),
    ("auto_detect", "yes"),
    ("auto_cloud", "true"),
    ("endpoint", "http://remote.example/v1/chat/completions"),
    ("endpoint", "https://user:secret@remote.example/v1/chat/completions"),
    ("endpoint", "https://remote.example/v1/chat/completions?key=secret"),
    ("endpoint", "https://remote.example/v1"),
    ("api_key_env", "token-value-with-dashes"),
])
def test_config_validation(key, value):
    with pytest.raises(ConfigError) as error:
        set_setting(Settings(), key, value)
    assert "secret" not in str(error.value)
    assert not config_path().exists()


def test_config_round_trip_and_consent_reset():
    settings = Settings()
    for key, value in (
        ("endpoint", "https://inference.example/v1/chat/completions"),
        ("model", "example/model"),
        ("provider", "openai-compatible"),
        ("auto_cloud", "true"),
    ):
        settings = set_setting(settings, key, value)
    assert load_settings() == settings
    assert tomllib.loads(as_toml(settings))["auto_cloud"] is True
    assert set_setting(settings, "model", "other/model").auto_cloud is False


def test_invalid_config_falls_back_to_local_preserving_privacy():
    config_path().parent.mkdir(parents=True)
    config_path().write_text("provider = invalid!")
    result = CliRunner().invoke(app, ["diagnose", "--cloud", "FileNotFoundError: demo.txt"])
    assert result.exit_code == 0
    assert "invalid TOML" in result.output
    assert "Local rules" in result.output
    assert recent(50) == []


def test_history_prunes_and_clears():
    result = diagnose_local(Failure(status=1)).model_copy(update={"summary": "token=fake-history-secret"})
    for status in range(1, 4):
        save(result, status, "Local rules", 2, "")
    entries = recent(2)
    assert [entry[1] for entry in entries] == [3, 2]
    assert entries[0][-1] == "token=[REDACTED]"
    assert CliRunner().invoke(app, ["history", "--clear"]).exit_code == 0
    save(result, 4, "Local rules", 0, "")
    assert recent(2) == []
