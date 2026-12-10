import os
import selectors
import shlex
import signal
from importlib.resources import files
from pathlib import Path
from subprocess import PIPE, Popen
from typing import BinaryIO, Literal

from .config import ConfigError, config_path, write_private
from .core import CAPTURE_LIMIT

Shell = Literal["bash", "zsh"]
_START = b"# >>> Faultline >>>"
_END = b"# <<< Faultline <<<"
_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)
_TTY_SIGNALS = (signal.SIGINT, signal.SIGQUIT)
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


def install(shell: Shell, rc: Path | None = None) -> Path:
    if rc is None:
        rc = (Path.home() / ".bashrc" if shell == "bash"
              else Path(os.environ.get("ZDOTDIR") or Path.home()) / ".zshrc")
    rc = rc.expanduser().resolve()
    try:
        original = rc.read_bytes()
    except FileNotFoundError:
        original = b""
    lines = original.splitlines(keepends=True)
    markers = [line.rstrip(b"\r\n") for line in lines]
    if markers.count(_START) != markers.count(_END) or markers.count(_START) > 1:
        raise ConfigError("the Faultline block in the shell startup file is incomplete or duplicated")
    if _START in markers and markers.index(_START) > markers.index(_END):
        raise ConfigError("the Faultline block in the shell startup file is out of order")
    resource = files("faultline").joinpath("shell", f"{shell}.sh")
    if not resource.is_file():
        resource = Path(__file__).resolve().parents[1] / "shell" / f"{shell}.sh"
    script = (config_path().parent / f"{shell}.sh").absolute()
    if rc == script.resolve():
        raise ConfigError("choose a startup file distinct from Faultline’s installed shell hook")
    write_private(script, resource.read_text(encoding="utf-8"))
    source = f"[[ ! -r {shlex.quote(str(script))} ]] || source {shlex.quote(str(script))}"
    block = b"\n".join((_START, os.fsencode(source), _END, b""))
    if _START in markers:
        start, end = markers.index(_START), markers.index(_END)
        updated = b"".join(lines[:start]) + block + b"".join(lines[end + 1:])
        if updated != original:
            rc.write_bytes(updated)
    else:
        with rc.open("ab") as file:
            file.write((b"\n" if original and not original.endswith(b"\n") else b"") + block)
    return rc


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


def execute(argv: list[str], *, capture: bool) -> tuple[int, str | None, str | None]:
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
        for number in _SIGNALS:
            previous[number] = signal.signal(number, forward)
        output = PIPE if capture else None
        with Popen(argv, stdout=output, stderr=output) as child:
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, _SIGNALS)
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
                    received = signal.sigtimedwait(_SIGNALS, wait)
                    # The terminal already delivered its interrupt to the child's process group.
                    if received and not (received.si_code == _SI_KERNEL and received.si_signo in _TTY_SIGNALS):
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
                                try:
                                    remaining = memoryview(data)
                                    while remaining:
                                        remaining = remaining[os.write(fd, remaining):]
                                except BrokenPipeError:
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
