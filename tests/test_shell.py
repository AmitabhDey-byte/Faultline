import errno
import os
import select
import shlex
import shutil
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from faultline.config import config_path
from faultline.shell import execute, install

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux terminal integration")

if sys.platform.startswith("linux"):
    import pty

CLI = Path(sys.executable).with_name("faultline.exe" if os.name == "nt" else "faultline")


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    home = tmp_path / "user's home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ZDOTDIR", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    monkeypatch.setenv("PATH", str(CLI.parent) + os.pathsep + os.environ["PATH"])


def invoke(*args):
    return subprocess.run([str(CLI), *args], capture_output=True, text=True, timeout=10)


@pytest.mark.parametrize("shell_name", ["bash", "zsh"])
@linux_only
def test_install_idempotent_and_preserves_user_rc(shell_name):
    rc = Path.home() / f".{shell_name}rc"
    rc.write_bytes(b"# Existing setup\nexport FOO=bar")
    rc.chmod(0o640)
    result = invoke("init", "--shell", shell_name)
    assert result.returncode == 0, result.stderr
    written = rc.read_text()
    assert written.startswith("# Existing setup\nexport FOO=bar\n")
    assert written.count("# >>> Faultline >>>") == 1
    assert shlex.quote(str(CLI)) in written
    assert rc.stat().st_mode & 0o777 == 0o640
    script = config_path().parent / f"{shell_name}.sh"
    assert script.stat().st_mode & 0o777 == 0o600
    assert invoke("init", "--shell", shell_name).returncode == 0
    assert rc.read_text() == written


def test_run_success_preserves_output_and_arguments():
    result = invoke("run", "--", sys.executable, "-c",
                    "import sys; print(sys.argv[1]); print('err', file=sys.stderr)", "--demo")
    assert (result.returncode, result.stdout, result.stderr) == (0, "--demo\n", "err\n")


def test_run_failure_diagnoses_and_preserves_status():
    result = invoke("run", "--", sys.executable, "-c",
                    "import sys; print('out'); print('FileNotFoundError: demo', file=sys.stderr); sys.exit(37)")
    assert result.returncode == 37
    assert result.stdout == "out\n"
    assert result.stderr.startswith("FileNotFoundError: demo\n")
    assert "A required path could not be found." in result.stderr


def test_missing_executable():
    result = invoke("run", "--", "faultline-test-executable-that-does-not-exist")
    assert result.returncode == 127
    assert "Command not found" in result.stderr


@linux_only
def test_run_propagates_signal_termination():
    result = invoke("run", "--", sys.executable, "-c",
                    "import os, signal; os.kill(os.getpid(), signal.SIGTERM)")
    assert result.returncode == -signal.SIGTERM
    assert result.stderr == ""


@linux_only
def test_run_forwards_wrapper_directed_signal():
    with subprocess.Popen(
        [str(CLI), "run", "--", sys.executable, "-u", "-c", "import time; print('ready'); time.sleep(30)"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as wrapper:
        try:
            assert select.select([wrapper.stdout], [], [], 5)[0]
            assert wrapper.stdout.readline() == b"ready\n"
            wrapper.send_signal(signal.SIGTERM)
            assert wrapper.communicate(timeout=5) == (b"", b"")
            assert wrapper.returncode == -signal.SIGTERM
        finally:
            if wrapper.poll() is None:
                wrapper.terminate()


def test_capture_bounds_and_dual_stream_drain():
    command = [sys.executable, "-c", "import os; os.write(1, b'x'*200000); "
               r"os.write(2, b'y'*200000 + b'\nFileNotFoundError: tail\n')"]
    status, stdout, stderr = execute(command, capture=True)
    assert (status, stdout, stderr) == (0, "", "FileNotFoundError: tail\n")


@contextmanager
def terminal_session(command):
    pid, fd = pty.fork()
    if pid == 0:
        os.environ.update(TERM="dumb", NO_COLOR="1")
        os.execv(command[0], command)
    try:
        yield fd
    finally:
        os.close(fd)
        try:
            os.kill(pid, signal.SIGHUP)
        except ProcessLookupError:
            pass
        os.waitpid(pid, 0)


def read_until(fd, marker):
    received = bytearray()
    deadline = time.monotonic() + 8
    while marker not in received and time.monotonic() < deadline:
        if select.select([fd], [], [], max(0, deadline - time.monotonic()))[0]:
            try:
                received.extend(os.read(fd, 4096))
            except OSError as error:
                if error.errno == errno.EIO:
                    break
                raise
    assert marker in received, received.decode(errors="replace")
    return bytes(received)


def shell_command(shell_name, rc):
    path = shutil.which(shell_name)
    if path is None:
        pytest.skip(f"{shell_name} is not on PATH")
    if shell_name == "bash":
        return [path, "--noprofile", "--rcfile", str(rc), "-i"]
    return [path, "-d", "-i"]


@pytest.mark.parametrize("shell_name", ["bash", "zsh"])
@linux_only
def test_interactive_hook_status_existing_hooks_and_recursion(shell_name):
    rc = Path.home() / f".{shell_name}rc"
    command = shell_command(shell_name, rc)
    if shell_name == "bash":
        existing_hook = (
            "_existing_prompt() { printf 'BASH_STATUS:%s\\n' \"$?\"; }\n"
            "if (( BASH_VERSINFO[0] > 5 || (BASH_VERSINFO[0] == 5 && BASH_VERSINFO[1] >= 1) )); then\n"
            "    PROMPT_COMMAND=(_existing_prompt)\n"
            "else\n"
            "    PROMPT_COMMAND=_existing_prompt\n"
            "fi\n"
        )
    else:
        existing_hook = (
            '_existing_prompt() { printf "ZSH_STATUS:%s\\n" "$?"; }\n'
            'precmd() { :; }\n'
            'precmd_functions=(_existing_prompt)\n'
        )
    rc.write_text(existing_hook + "PS1='READY> '\nunset HISTFILE\n")
    install(shell_name)
    with terminal_session(command) as fd:
        read_until(fd, b"READY> ")
        os.write(fd, b"(exit 17)\n")
        read_until(fd, b"Ask Faultline to explain? [Y/n]")
        os.write(fd, b"\n")
        diagnosed = read_until(fd, b"READY> ")
        assert b"available context is insufficient" in diagnosed
        assert f"{shell_name.upper()}_STATUS:17".encode() in diagnosed
        os.write(fd, b'printf "STATUS=%s\\n" "$?"\n')
        assert b"\r\nSTATUS=17\r\n" in read_until(fd, b"READY> ")

        os.write(fd, b"faultline run -- false\n")
        nested = read_until(fd, b"READY> ")
        assert b"exited with status 1" in nested
        assert b"Ask Faultline" not in nested

        assert invoke("config", "auto_detect", "false").returncode == 0
        os.write(fd, b"false\n")
        assert b"Ask Faultline" not in read_until(fd, b"READY> ")


@pytest.mark.parametrize("shell_name", ["bash", "zsh"])
@linux_only
def test_hook_is_inert_in_noninteractive_shell(shell_name):
    binary = shutil.which(shell_name)
    if binary is None:
        pytest.skip(f"{shell_name} is not on PATH")
    install(shell_name)
    source = shlex.quote(str(config_path().parent / f"{shell_name}.sh"))
    result = subprocess.run(
        [binary, "-c", f"source {source}; false; exit $?"], capture_output=True, timeout=5,
    )
    assert (result.returncode, result.stdout, result.stderr) == (1, b"", b"")


@pytest.mark.parametrize("shell_name", ["bash", "zsh"])
@linux_only
def test_faultline_shell_diagnoses_terminal_output(shell_name):
    if shutil.which(shell_name) is None:
        pytest.skip(f"{shell_name} is not on PATH")
    rc = Path.home() / f".{shell_name}rc"
    rc.write_text("PS1='READY> '\nunset HISTFILE\n" + ("HISTCONTROL=ignoreboth\n" if shell_name == "bash" else ""))
    command = [str(CLI), "shell", "--shell", shell_name]
    with terminal_session(command) as fd:
        read_until(fd, b"READY> ")
        fail = shlex.join([sys.executable, "-c", "open('missing-invoice.json')"])
        for _ in range(2):
            os.write(fd, fail.encode() + b"\n")
            shown = read_until(fd, b"Ask Faultline to explain? [Y/n]")
            assert b"FileNotFoundError" in shown
            os.write(fd, b"\n")
            diagnosed = read_until(fd, b"READY> ")
            assert b"A required path could not be found." in diagnosed

        os.write(fd, b"\n")
        assert b"Ask Faultline" not in read_until(fd, b"READY> ")

        os.write(fd, b"(exit 17)\n")
        read_until(fd, b"Ask Faultline to explain? [Y/n]")
        os.write(fd, b"\n")
        fresh = read_until(fd, b"READY> ")
        assert b"The command exited with status 17." in fresh
        assert b"A required path could not be found." not in fresh


@pytest.mark.parametrize("login", [False, True])
@linux_only
def test_new_bash_captures_output_automatically(login):
    (Path.home() / ".profile").write_text('. "$HOME/.bashrc"\nprintf "PROFILE READY\\n"\n')
    (Path.home() / ".bashrc").write_text("printf 'BASHRC LOADED\\n'\nunset HISTFILE\nPS1='READY> '\n")
    assert invoke("init", "--shell", "bash", "--capture").returncode == 0
    command = ["/bin/bash", "--login", "-i"] if login else ["/bin/bash", "-i"]
    with terminal_session(command) as fd:
        startup = read_until(fd, b"READY> ")
        assert startup.count(b"Faultline shell is active") == 1
        assert startup.count(b"BASHRC LOADED") == 1
        assert (b"PROFILE READY" in startup) is login
        fail = shlex.join([sys.executable, "-c", "open('missing-invoice.json')"])
        os.write(fd, fail.encode() + b"\n")
        read_until(fd, b"Ask Faultline to explain? [Y/n]")
        os.write(fd, b"\n")
        assert b"A required path could not be found." in read_until(fd, b"READY> ")


@linux_only
def test_automatic_capture_can_be_disabled():
    profile = Path.home() / ".profile"
    original = '#!/bin/sh\nexport EXAMPLE=keep\n'
    profile.write_text(original)
    rc = Path.home() / ".bashrc"
    rc.write_text("PS1='READY> '\n")
    for _ in range(2):
        assert invoke("init", "--shell", "bash", "--capture").returncode == 0
    assert profile.read_text().startswith("#!/bin/sh\n")
    assert profile.read_text().count("# >>> Faultline automatic capture >>>") == 1
    assert rc.read_text().count("# >>> Faultline automatic capture >>>") == 1
    assert invoke("init", "--shell", "bash", "--no-capture").returncode == 0
    assert profile.read_text() == original
    assert "Faultline automatic capture" not in rc.read_text()
    assert "# >>> Faultline >>>" in rc.read_text()


@linux_only
def test_passthrough_preserves_terminal_file_descriptors():
    command = [str(CLI), "run", "--passthrough", "--", sys.executable,
               "-c", "import os; print('tty:', *(os.isatty(n) for n in (0, 1, 2)))"]
    with terminal_session(command) as fd:
        assert b"tty: True True True" in read_until(fd, b"tty: True True True")


@linux_only
def test_foreground_stdin_and_ctrl_c(monkeypatch):
    monkeypatch.setenv("PS1", "READY> ")
    child = "import time; print('GOT=' + input('\\nInput> '), flush=True); time.sleep(30)"
    command = shlex.join([str(CLI), "run", "--", sys.executable, "-u", "-c", child])
    with terminal_session(["/bin/bash", "--noprofile", "--norc", "-i"]) as fd:
        read_until(fd, b"READY> ")
        os.write(fd, command.encode() + b"\n")
        read_until(fd, b"\r\nInput> ")
        os.write(fd, b"from tty\n")
        read_until(fd, b"GOT=from tty")
        os.write(fd, b"\x03")
        final = read_until(fd, b"READY> ")
        assert b"Faultline" not in final
        assert b"KeyboardInterrupt" in final
        assert b"lost sys.stderr" not in final
        os.write(fd, b'printf "EXIT=%s\\n" "$?"\n')
        read_until(fd, b"\r\nEXIT=130\r\n")
