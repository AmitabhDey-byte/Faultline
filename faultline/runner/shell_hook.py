import os
import shlex
import shutil
from pathlib import Path
from subprocess import run

from ..context import SourceWindow
from ..context.paths import source_path
from ..shell import external_launch


def choice() -> str:
    try:
        if os.name == "nt":
            from msvcrt import getwch

            key = getwch()
        else:
            import termios
            import tty

            with open("/dev/tty", "rb", buffering=0) as terminal:
                fd = terminal.fileno()
                attributes = termios.tcgetattr(fd)
                try:
                    tty.setcbreak(fd)
                    key = terminal.read(1).decode("ascii", errors="ignore")
                finally:
                    termios.tcsetattr(fd, termios.TCSANOW, attributes)
    except (OSError, KeyboardInterrupt):
        return "s"
    return key.lower() if key.lower() in {"a", "e"} else "s"


def open_editor(source: SourceWindow) -> int:
    editor = os.environ.get("EDITOR", "")
    if not editor:
        raise ValueError("set EDITOR to a command that opens files at a line number")
    command = shlex.split(editor, posix=os.name != "nt")
    if os.name == "nt":
        command = [arg.strip('"') for arg in command]
    if not command:
        raise ValueError("EDITOR is empty")
    path = source_path(source.root, source.path)
    name = Path(command[0]).stem.lower()
    if name in {"cmd", "powershell", "pwsh", "bash", "sh", "zsh", "fish"}:
        raise ValueError("set EDITOR to a direct editor executable")
    if os.name == "nt":
        found = shutil.which(command[0])
        if found is None:
            raise ValueError("the configured editor executable was not found")
        native = Path(found)
        if native.suffix.lower() in {".cmd", ".bat"} and name in {"code", "codium", "code-insiders"}:
            app = {"code": "Code.exe", "codium": "VSCodium.exe", "code-insiders": "Code - Insiders.exe"}[name]
            native = native.parent.parent / app
        if native.suffix.lower() != ".exe" or not native.is_file():
            raise ValueError("set EDITOR to the editor's native executable on Windows")
        command[0] = str(native)
    if name in {"code", "codium", "code-insiders"}:
        args = ["--goto", f"{path}:{source.line}"]
    elif name == "notepad++":
        args = [f"-n{source.line}", str(path)]
    elif name == "notepad":
        raise ValueError("set EDITOR to an editor that accepts a line number")
    else:
        args = [f"+{source.line}", str(path)]
    with external_launch() as env:
        return run([*command, *args], cwd=source.root, env=env, check=False).returncode
