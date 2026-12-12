import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit


@dataclass(frozen=True)
class Frame:
    path: str
    line: int
    column: int | None = None


_PYTHON = re.compile(r"""^\s*File ["']([^"']+)["'], line (\d{1,9})(?!\d)""")
_SOURCE = r".+?\.(?:c|cc|cpp|cxx|h|hh|hpp|rs|go|js|jsx|mjs|cjs|ts|tsx|mts|cts)"
_RUST = re.compile(rf"^\s*-->\s+({_SOURCE}):(\d{{1,9}}):(\d{{1,9}})\s*$")
_COMPILER = re.compile(rf"^\s*({_SOURCE}):(\d{{1,9}})(?::(\d{{1,9}}))?:\s*(?:fatal error:|error[: ]|.+)", re.I)
_NODE = re.compile(rf"^\s*at\s+(?:.+?\s+\()?({_SOURCE}):(\d{{1,9}}):(\d{{1,9}})\)?\s*$")
_GO = re.compile(rf"^\s*({_SOURCE}):(\d{{1,9}})\s+\+0x[0-9a-f]+", re.I)
_NOISE = re.compile(r"(?:^|[/\\])(?:site-packages|dist-packages|node_modules|\.venv|venv|GOROOT)(?:[/\\]|$)", re.I)
_STDLIB = re.compile(r"[/\\](?:lib[/\\]python\d+\.\d+|python\d*[/\\]lib|go[/\\]src)[/\\]", re.I)


def frames(stderr: str) -> list[Frame]:
    python, others = [], []
    for line in stderr.splitlines()[-200:]:
        match = _PYTHON.match(line)
        if match:
            path, number = match.groups()
            if not (_NOISE.search(path) or _STDLIB.search(path) or path.startswith("<")):
                python.append(Frame(path, int(number)))
            continue
        match = _RUST.match(line) or _NODE.match(line) or _COMPILER.match(line) or _GO.match(line)
        if not match:
            continue
        path, number, *columns = match.groups()
        if path.startswith("file://"):
            try:
                parsed = urlsplit(path)
            except ValueError:
                continue
            if parsed.netloc not in {"", "localhost"}:
                continue
            path = unquote(parsed.path)
            if re.match(r"^/[a-zA-Z]:/", path):
                path = path[1:]
        if not (_NOISE.search(path) or _STDLIB.search(path)):
            others.append(Frame(path, int(number), int(columns[0]) if columns and columns[0] else None))
    return [*reversed(python), *others]
