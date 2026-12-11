import os
import selectors
import shlex
import shutil
import signal
import sys
import time
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path
from subprocess import PIPE, Popen, TimeoutExpired, list2cmdline
from typing import BinaryIO, Literal

from .config import ConfigError, config_path, write_private
from .core import CAPTURE_LIMIT

Shell = Literal["bash", "zsh"]
_START = b"# >>> Faultline >>>"
_END = b"# <<< Faultline <<<"
_CAPTURE = b"# >>> Faultline automatic capture >>>", b"# <<< Faultline automatic capture <<<"
_LOGIN = b"# >>> Faultline login hook >>>", b"# <<< Faultline login hook <<<"
_SI_KERNEL = 128


def active_shell() -> Shell:
    try:
        parent = Path(f"/proc/{os.getppid()}/comm").read_text().strip()
    except OSError:
        parent = ""
    name = parent if parent in {"bash", "zsh"} else Path(os.environ.get("SHELL", "")).name
    if name == "bash":
        return "bash"
    if name == "zsh":
        return "zsh"
    raise ConfigError("could not detect Bash or Zsh. Pass --shell bash or --shell zsh.")


def select_shell(name: str | None) -> Shell:
    if name is None:
        return active_shell()
    if name == "bash" or name == "zsh":
        return name
    raise ConfigError("--shell must be bash or zsh")


def hook_code(shell: Shell) -> str:
    resource = files("faultline").joinpath("shell", f"{shell}.sh")
    if not resource.is_file():
        resource = Path(__file__).resolve().parents[1] / "shell" / f"{shell}.sh"
    return resource.read_text(encoding="utf-8")


def launcher_path() -> str:
    entrypoint = Path(sys.argv[0])
    if entrypoint.name == "faultline":
        return str(entrypoint.absolute())
    installed = Path(sys.executable).with_name("faultline")
    if installed.is_file():
        return str(installed.absolute())
    if found := shutil.which("faultline"):
        return found
    raise ConfigError("the faultline launcher is missing")


def install(
    shell: Shell, rc: Path | None = None, *, executable: str = "faultline", capture: bool | None = None,
) -> Path:
    if capture is not None and (shell != "bash" or rc is not None):
        raise ConfigError("automatic capture uses Bash's standard startup files")
    if rc is None:
        rc = (Path.home() / ".bashrc" if shell == "bash"
              else Path(os.environ.get("ZDOTDIR") or Path.home()) / ".zshrc")
    rc = rc.expanduser().resolve()
    script = (config_path().parent / f"{shell}.sh").absolute()
    if rc == script.resolve():
        raise ConfigError("choose a startup file distinct from Faultline’s installed shell hook")
    script_arg = shlex.quote(str(script))
    launch_arg = shlex.quote(executable)
    source = f"[[ ! -r {script_arg} ]] || source {script_arg} {launch_arg}"
    original = _read_startup(rc)
    updated = _edit_block(original, (_START, _END), source)
    if capture is not None:
        launch = _capture_startup(launch_arg, login=False) if capture else ""
        updated = _edit_block(updated, _CAPTURE, launch, prepend=True)
    edits = [(rc, original, updated)]
    if capture is not None:
        profiles = [Path.home() / name for name in (".bash_profile", ".bash_login", ".profile")]
        readable = [path for path in profiles if path.is_file() and os.access(path, os.R_OK)]
        active = (readable or profiles[-1:])[0].resolve()
        targets = (active,) if capture else tuple(dict.fromkeys(path.resolve() for path in readable))
        for profile in targets:
            if profile == rc or profile == script.resolve():
                raise ConfigError("choose separate Bash login and interactive startup files")
            original = _read_startup(profile)
            launch = _capture_startup(launch_arg, login=True) if capture else ""
            updated = _edit_block(original, _CAPTURE, launch, prepend=True)
            login_hook = 'if [ -n "${BASH_VERSION-}" ]; then\n    ' + source + '\nfi'
            edits.append((profile, original, _edit_block(updated, _LOGIN, login_hook if capture else "")))
    write_private(script, hook_code(shell))
    for path, original, updated in edits:
        if updated != original:
            path.write_bytes(updated)
    return rc


def _read_startup(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return b""


def _edit_block(original: bytes, boundaries: tuple[bytes, bytes], content: str, *, prepend: bool = False) -> bytes:
    start, end = boundaries
    block = b"\n".join((start, os.fsencode(content), end, b"")) if content else b""
    lines = original.splitlines(keepends=True)
    markers = [line.rstrip(b"\r\n") for line in lines]
    if markers.count(start) != markers.count(end) or markers.count(start) > 1:
        raise ConfigError("the Faultline block in the shell startup file is incomplete or duplicated")
    if start in markers:
        begin, finish = markers.index(start), markers.index(end)
        if begin > finish:
            raise ConfigError("the Faultline block in the shell startup file is out of order")
        return b"".join(lines[:begin]) + block + b"".join(lines[finish + 1:])
    if not block:
        return original
    if prepend:
        if original.startswith(b"#!"):
            first, _, remainder = original.partition(b"\n")
            return first + b"\n" + block + remainder
        return block + original
    return original + (b"\n" if original and not original.endswith(b"\n") else b"") + block


def _capture_startup(executable: str, *, login: bool) -> str:
    login_test = "shopt -q login_shell" if login else "! shopt -q login_shell"
    login_flag = " --login" if login else ""
    return (
        'if [ -n "${BASH_VERSION-}" ] &&\n'
        '   [[ $- == *i* && -t 0 && -t 1 && -t 2 &&\n'
        '      -z ${BASH_EXECUTION_STRING+x} && -z ${FAULTLINE_TERMINAL_SESSION-} &&\n'
        f'      -z ${{FAULTLINE_NO_CAPTURE-}} && -x {executable} ]] && {login_test}; then\n'
        f'    exec {executable} shell --shell bash{login_flag}\n'
        'fi'
    )


class Tail:
    def __init__(self, limit: int = CAPTURE_LIMIT):
        self.data = bytearray()
        self.limit = limit
        self.truncated = False

    def append(self, chunk: bytes) -> None:
        self.data.extend(chunk)
        if len(self.data) > self.limit:
            self.truncated = True
            del self.data[:-self.limit]

    def text(self) -> str:
        data = self.data.partition(b"\n")[2] if self.truncated else self.data
        return data.decode("utf-8", errors="replace")


def read_tail(stream: BinaryIO) -> str:
    tail = Tail()
    while chunk := stream.read(CAPTURE_LIMIT):
        tail.append(chunk)
    return tail.text()


def format_command(argv: list[str]) -> str:
    return list2cmdline(argv) if os.name == "nt" else shlex.join(argv)


@contextmanager
def external_launch():
    bundle = getattr(sys, "_MEIPASS", None)
    if not bundle:
        yield None
    elif os.name == "nt":
        import ctypes

        set_directory = ctypes.windll.kernel32.SetDllDirectoryW
        set_directory(None)
        try:
            yield None
        finally:
            set_directory(str(bundle))
    else:
        env = os.environ.copy()
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if original is None:
            env.pop("LD_LIBRARY_PATH", None)
        else:
            env["LD_LIBRARY_PATH"] = original
        yield env


def _spawn(argv: list[str], capture: bool) -> Popen[bytes]:
    output = PIPE if capture else None
    with external_launch() as env:
        return Popen(argv, stdout=output, stderr=output, env=env)


def _write_output(fd: int, data: bytes) -> bool:
    try:
        remaining = memoryview(data)
        while remaining:
            remaining = remaining[os.write(fd, remaining):]
        return True
    except BrokenPipeError:
        return False


def execute(argv: list[str], *, capture: bool) -> tuple[int, str | None, str | None]:
    if os.name == "nt":
        return _execute_windows(argv, capture)
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)
    tty_signals = (signal.SIGINT, signal.SIGQUIT)
    child: Popen[bytes] | None = None
    pending: list[int] = []
    previous = {}
    mask = None

    def forward(number: int, _frame) -> None:
        if child is None:
            pending.append(number)
        else:
            child.send_signal(number)

    try:
        for number in signals:
            previous[number] = signal.signal(number, forward)
        with _spawn(argv, capture) as child:
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
            for number in pending:
                child.send_signal(number)
            stdout, stderr = Tail(), Tail()
            with selectors.DefaultSelector() as readable:
                if child.stdout is not None and child.stderr is not None:
                    readable.register(child.stdout, selectors.EVENT_READ, (1, stdout))
                    readable.register(child.stderr, selectors.EVENT_READ, (2, stderr))
                while True:
                    exited = child.poll() is not None
                    has_streams = bool(readable.get_map())
                    wait = 0.0 if exited or has_streams else 0.1
                    received = signal.sigtimedwait(signals, wait)
                    # The terminal already delivered its interrupt to the child's process group.
                    if received and not (received.si_code == _SI_KERNEL and received.si_signo in tty_signals):
                        child.send_signal(received.si_signo)
                    events = readable.select(0 if exited else 0.05) if has_streams else ()
                    for key, _ in events:
                        fd, tail = key.data
                        if exited:
                            os.set_blocking(key.fd, False)
                        for _ in range(32 if exited else 1):
                            try:
                                data = os.read(key.fd, 65536)
                            except BlockingIOError:
                                break
                            if data:
                                tail.append(data)
                                if not _write_output(fd, data):
                                    data = b""
                            if not data:
                                readable.unregister(key.fileobj)
                                key.fileobj.close()
                                break
                    if exited:
                        break
            return child.wait(), stdout.text() if capture else None, stderr.text() if capture else None
    finally:
        if mask is not None:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        for number, handler in previous.items():
            signal.signal(number, handler)


def _execute_windows(argv: list[str], capture: bool) -> tuple[int, str | None, str | None]:
    from _winapi import PeekNamedPipe
    from msvcrt import get_osfhandle, setmode

    with _spawn(argv, capture) as child:
        modes = {}
        try:
            if child.stdout is None or child.stderr is None:
                return child.wait(), None, None
            stdout, stderr = Tail(), Tail()
            streams = {1: (child.stdout, stdout), 2: (child.stderr, stderr)}
            for fd in streams:
                modes[fd] = setmode(fd, os.O_BINARY)
            while streams:
                exited = child.poll() is not None
                advanced = False
                for fd, (stream, tail) in list(streams.items()):
                    # Anonymous Windows pipes cannot be waited on with selectors.
                    for _ in range(32 if exited else 1):
                        try:
                            available, _ = PeekNamedPipe(get_osfhandle(stream.fileno()), 0)
                        except BrokenPipeError:
                            stream.close()
                            del streams[fd]
                            break
                        if not available:
                            break
                        data = os.read(stream.fileno(), min(65536, available))
                        if not data:
                            break
                        advanced = True
                        tail.append(data)
                        if not _write_output(fd, data):
                            stream.close()
                            del streams[fd]
                            break
                if exited:
                    break
                if not advanced:
                    time.sleep(0.01)
            return child.wait(), stdout.text(), stderr.text()
        except KeyboardInterrupt:
            try:
                child.wait(timeout=2)
            except TimeoutExpired:
                child.terminate()
                child.wait()
            return 130, None, None
        finally:
            for fd, mode in modes.items():
                setmode(fd, mode)
