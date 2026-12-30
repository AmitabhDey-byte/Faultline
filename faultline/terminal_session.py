import errno
import os
import pty
import re
import select
import shlex
import signal
import socket
import sys
import tempfile
import termios
import tty
from pathlib import Path
from uuid import uuid4

from .core import CAPTURE_LIMIT
from .shell import Shell, Tail, _write_output, external_launch, hook_code

_DIRECTORY_PREFIX = "faultline-terminal-"
_SESSION = "FAULTLINE_TERMINAL_SESSION"
_EXECUTABLE = "FAULTLINE_TERMINAL_EXECUTABLE"
_REQUEST = re.compile(rb"(last;)?([0-9a-f]{32})")
_MAX_ACTION = len(b"last;") + 32


def _marker(session: Path) -> bytes:
    return f"\x1b]777;{session.name};".encode()


class _Capture:
    def __init__(self, session: Path) -> None:
        self.session = session
        self.marker = _marker(session)
        self.pending = b""
        self.tail = Tail()
        self.last_failure = b""

    def _show(self, data: bytes) -> None:
        if data:
            _write_output(sys.stdout.fileno(), data)
            self.tail.append(data)

    def receive(self, block: bytes) -> None:
        data = self.pending + block
        self.pending = b""
        while data:
            start = data.find(self.marker)
            if start == -1:
                # An escape sequence can be split by a PTY read.
                escape = data.rfind(b"\x1b")
                if escape >= 0 and self.marker.startswith(data[escape:]):
                    self.pending = data[escape:]
                    data = data[:escape]
                self._show(data)
                return
            self._show(data[:start])
            end = data.find(b"\x07", start + len(self.marker))
            if end == -1:
                if len(data) - start <= len(self.marker) + _MAX_ACTION:
                    self.pending = data[start:]
                    return
                self._show(data[start:start + len(self.marker)])
                data = data[start + len(self.marker):]
                continue
            action = data[start + len(self.marker):end]
            if action == b"reset":
                self.tail = Tail()
            elif action == b"remember":
                self.last_failure = self.tail.text().encode()[-CAPTURE_LIMIT:]
            elif request := _REQUEST.fullmatch(action):
                tail = self.last_failure if request[1] else self.tail.text().encode()[-CAPTURE_LIMIT:]
                with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
                    channel.setblocking(False)
                    try:
                        channel.sendto(tail, str(self.session / request[2].decode()))
                    except OSError:
                        pass
            data = data[end + 1:]


def _capture_session() -> Path | None:
    directory = os.environ.get(_SESSION)
    if not directory:
        return None
    session = Path(directory)
    if session.parent != Path("/tmp") or not session.name.startswith(_DIRECTORY_PREFIX):
        return None
    return session


def remember_output() -> None:
    if session := _capture_session():
        try:
            with open("/dev/tty", "wb", buffering=0) as terminal:
                terminal.write(_marker(session) + b"remember\x07")
        except OSError:
            pass


def output_tail(*, last_failure: bool = False) -> str | None:
    session = _capture_session()
    if session is None:
        return None
    request = uuid4().hex
    address = session / request
    bound = False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel, open("/dev/tty", "wb", buffering=0) as terminal:
            channel.bind(str(address))
            bound = True
            channel.settimeout(1)
            action = f"last;{request}" if last_failure else request
            terminal.write(_marker(session) + action.encode() + b"\x07")
            return channel.recv(CAPTURE_LIMIT).decode("utf-8", errors="replace").strip() or None
    except OSError:
        return None
    finally:
        if bound:
            address.unlink(missing_ok=True)


def _startup(shell: Shell, session: Path, env: dict[str, str], *, login: bool) -> list[str]:
    if shell == "bash" and login:
        return ["bash", "--login", "-i"]
    hook = session / "hook"
    hook.write_text(hook_code(shell), encoding="utf-8")
    source_hook = f"unset _faultline_loaded\nsource {shlex.quote(str(hook))}\n"
    if shell == "bash":
        rc = session / "bashrc"
        rc.write_text(
            '_faultline_loaded=1\n[[ ! -r ~/.bashrc ]] || source ~/.bashrc\n' + source_hook,
            encoding="utf-8",
        )
        return ["bash", "--rcfile", str(rc), "-i"]
    # Let .zshenv choose the user's startup directory, then restore it before reading .zshrc.
    old_zdotdir = env.get("ZDOTDIR")
    restore = f"export ZDOTDIR={shlex.quote(old_zdotdir)}" if old_zdotdir is not None else "unset ZDOTDIR"
    (session / ".zshenv").write_text(
        restore + '\n[[ ! -r "${ZDOTDIR:-$HOME}/.zshenv" ]] || source "${ZDOTDIR:-$HOME}/.zshenv"\n'
        '_faultline_zdotdir=${ZDOTDIR-}\n_faultline_zdotdir_set=${ZDOTDIR+x}\n'
        f'ZDOTDIR={shlex.quote(str(session))}\n',
        encoding="utf-8",
    )
    (session / ".zshrc").write_text(
        'if [[ $_faultline_zdotdir_set ]]; then ZDOTDIR=$_faultline_zdotdir; else unset ZDOTDIR; fi\n'
        'unset _faultline_zdotdir _faultline_zdotdir_set\n_faultline_loaded=1\n'
        '[[ ! -r "${ZDOTDIR:-$HOME}/.zshrc" ]] || source "${ZDOTDIR:-$HOME}/.zshrc"\n' + source_hook,
        encoding="utf-8",
    )
    env["ZDOTDIR"] = str(session)
    return ["zsh", "-i"]


def run(shell: Shell, executable: str, *, login: bool = False) -> int:
    stdin = sys.stdin.fileno()
    attributes = termios.tcgetattr(stdin)
    size = termios.tcgetwinsize(stdin)
    with tempfile.TemporaryDirectory(prefix=_DIRECTORY_PREFIX, dir="/tmp") as temporary, external_launch() as child_env:
        session = Path(temporary)
        env = (child_env or os.environ).copy()
        env.update({_SESSION: temporary, _EXECUTABLE: str(Path(executable).resolve())})
        argv = _startup(shell, session, env, login=login)
        pid, master = pty.fork()
        if pid == 0:
            try:
                termios.tcsetattr(0, termios.TCSANOW, attributes)
                termios.tcsetwinsize(0, size)
                os.execvpe(argv[0], argv, env)
            except OSError as error:
                os.write(2, f"Faultline could not start {shell}: {error.strerror}\n".encode())
                os._exit(127)

        def resize(*_args: object) -> None:
            try:
                termios.tcsetwinsize(master, termios.tcgetwinsize(stdin))
            except OSError:
                pass

        def terminate(number: int, _frame: object) -> None:
            raise SystemExit(128 + number)

        handlers = {
            signal.SIGWINCH: signal.signal(signal.SIGWINCH, resize),
            signal.SIGHUP: signal.signal(signal.SIGHUP, terminate),
            signal.SIGTERM: signal.signal(signal.SIGTERM, terminate),
        }
        capture = _Capture(session)
        try:
            tty.setraw(stdin, termios.TCSANOW)
            while True:
                available, _, _ = select.select([stdin, master], [], [])
                if master in available:
                    try:
                        data = os.read(master, 16384)
                    except OSError as error:
                        if error.errno != errno.EIO:
                            raise
                        break
                    if not data:
                        break
                    capture.receive(data)
                if stdin in available:
                    data = os.read(stdin, 4096)
                    if not data:
                        break
                    _write_output(master, data)
        finally:
            os.close(master)
            try:
                termios.tcsetattr(stdin, termios.TCSANOW, attributes)
            except OSError:
                pass
            for number, handler in handlers.items():
                signal.signal(number, handler)
            status = os.waitpid(pid, 0)[1]
        result = os.waitstatus_to_exitcode(status)
        return result if result >= 0 else 128 - result
