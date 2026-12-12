"""Local source and version evidence for diagnostics."""

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .env_inspector import versions
from .paths import project_root, read_source, source_path
from .trace_parser import frames


@dataclass(frozen=True)
class SourceWindow:
    root: Path
    path: Path
    relative: str
    line: int
    first: int
    last: int
    digest: str
    protected_lines: frozenset[int]
    evidence: dict


def inspect_error(
    output: str, argv: list[str] | None, clean: Callable[[str], str], *, cwd: Path | None = None,
) -> tuple[dict | None, SourceWindow | None]:
    try:
        directory = (cwd or Path.cwd()).resolve()
        root = project_root(directory)
    except (OSError, RuntimeError):
        return None, None
    source = None
    for frame in frames(output):
        candidate = Path(frame.path)
        for base in dict.fromkeys((directory, root)):
            try:
                path = source_path(root, base / candidate)
                raw, content, _ = read_source(path)
            except (OSError, UnicodeError, ValueError):
                continue
            normalized = content.replace("\r\n", "\n")
            lines = normalized.split("\n")
            if lines[-1] == "":
                lines.pop()
            if not 1 <= frame.line <= len(lines):
                continue
            relative = path.relative_to(root).as_posix()
            safe_name = clean(relative)
            if safe_name != relative:
                continue
            first, last = max(1, frame.line - 15), min(len(lines), frame.line + 15)
            excerpt = lines[first - 1:last]
            all_cleaned = clean(normalized.removesuffix("\n")).split("\n")
            cleaned = all_cleaned[first - 1:last] if len(all_cleaned) == len(lines) else []
            protected = frozenset(first + i for i, (a, b) in enumerate(zip(excerpt, cleaned)) if a != b)
            if len(cleaned) != len(excerpt):
                protected = frozenset(range(first, last + 1))
                cleaned = ["[REDACTED]"] * len(excerpt)
            protected |= frozenset(first + i for i, value in enumerate(cleaned) if len(value) > 500)
            cleaned = [value if len(value) <= 500 else value[:500] + " [TRUNCATED]" for value in cleaned]
            evidence = {
                "file": relative, "line": frame.line, "column": frame.column,
                "first_line": first, "last_line": last, "lines": cleaned,
            }
            source = SourceWindow(
                root, path, relative, frame.line, first, last, hashlib.sha256(raw).hexdigest(), protected, evidence,
            )
            break
        if source:
            break
    try:
        runtime = versions(argv, directory, root, output, source.path if source else None)
    except (OSError, ValueError):
        runtime = {}
    runtime = {clean(name): clean(value) for name, value in runtime.items() if not re.search(r"[\r\n]", name)}
    evidence = {}
    if source:
        evidence["source"] = source.evidence
    if runtime:
        evidence["versions"] = runtime
    return evidence or None, source
