import difflib
import hashlib
import re
import unicodedata
from dataclasses import dataclass

from ..context import SourceWindow
from ..context.paths import read_source, source_path
from .contract import CodePatch


@dataclass(frozen=True)
class ReviewedPatch:
    source: SourceWindow
    original: bytes
    updated: bytes
    diff: tuple[str, ...]


def _indentation(lines: list[str]) -> set[str]:
    styles = set()
    for line in lines:
        if line.strip() and (prefix := re.match(r"[ \t]+", line)):
            styles.update("tabs" if char == "\t" else "spaces" for char in prefix[0])
    return styles


def preview_patch(source: SourceWindow, proposal: CodePatch) -> ReviewedPatch:
    if proposal.target_file != source.relative:
        raise ValueError("the proposal targets a different file from the reported error")
    start, end = proposal.start_line, proposal.end_line
    if not source.first <= start <= end <= source.last or end - start >= 25:
        raise ValueError("the proposal is outside the reviewed source window")
    if any(line in source.protected_lines for line in range(start, end + 1)):
        raise ValueError("the proposal touches redacted or truncated source")
    if any(any(unicodedata.category(char) in {"Cc", "Cf", "Zl", "Zp"} and char != "\t" for char in line)
           or "[REDACTED" in line or "[HOME]" in line for line in proposal.replacement_lines):
        raise ValueError("replacement lines contain control characters or redaction markers")
    path = source_path(source.root, source.path)
    raw, text, encoding = read_source(path)
    if hashlib.sha256(raw).hexdigest() != source.digest:
        raise ValueError("the source changed after diagnosis")
    normalized = text.replace("\r\n", "\n")
    if "\r" in normalized or ("\r\n" in text and normalized.count("\n") != text.count("\r\n")):
        raise ValueError("the source uses mixed or unsupported line endings")
    newline = "\r\n" if "\r\n" in text else "\n"
    final_newline = normalized.endswith("\n")
    original = normalized.split("\n")
    if final_newline:
        original.pop()
    indentation = _indentation(original[source.first - 1:source.last])
    if len(indentation) == 1 and _indentation(proposal.replacement_lines) - indentation:
        raise ValueError("replacement indentation differs from the surrounding source")
    updated = original[:start - 1] + proposal.replacement_lines + original[end:]
    changed = sum((j - i) + (b - a) for op, i, j, a, b in
                  difflib.SequenceMatcher(None, original, updated, autojunk=True).get_opcodes() if op != "equal")
    if not 1 <= changed <= 25:
        raise ValueError("the proposal must change between 1 and 25 lines")
    diff = tuple(difflib.unified_diff(original, updated, f"a/{source.relative}",
                                     f"b/{source.relative}", n=4, lineterm=""))
    content = newline.join(updated) + (newline if final_newline and updated else "")
    return ReviewedPatch(source, raw, content.encode(encoding), diff)
