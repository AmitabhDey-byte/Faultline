import re
import shlex
from dataclasses import dataclass, replace
from typing import Literal


StageKind = Literal["success", "failed", "no_match", "predicate", "broken_pipe", "interrupted", "unknown"]
_COMPOUND = {"!", "case", "coproc", "do", "done", "elif", "else", "fi", "for", "function",
             "if", "repeat", "select", "then", "time", "until", "while", "[["}
_QUIET_STAGES = {"success", "no_match", "predicate", "broken_pipe", "interrupted"}
_PIPE = {"|", "|&"}
_SEPARATOR = {";", "\n"}
_STAGES_LIMIT = 64
_BROKEN_PIPE_OUTPUT = re.compile(r"^\s*([^:\r\n]+):[^\r\n]*\bbroken pipe\b", re.I | re.M)
_STAGE_LABELS: dict[StageKind, str] = {
    "success": "succeeded",
    "failed": "nonzero status",
    "no_match": "no matches reported",
    "predicate": "condition false or differences found",
    "broken_pipe": "possible broken pipe",
    "interrupted": "interrupted",
    "unknown": "stage status unavailable",
}


@dataclass(frozen=True)
class PipelineStage:
    command: str | None
    status: int | None
    kind: StageKind


@dataclass(frozen=True)
class PipelineContext:
    shell: Literal["bash", "zsh"]
    exit_status: int
    pipefail: bool
    stages: tuple[PipelineStage, ...]

    @property
    def has_statuses(self) -> bool:
        return self.stages[0].status is not None

    @property
    def should_diagnose(self) -> bool:
        if self.exit_status != 0:
            return True
        return any(
            stage.kind not in _QUIET_STAGES and (stage.command is not None or (stage.status or 0) > 1)
            for stage in self.stages
        )


def _operators(command: str) -> list[tuple[int, str]] | None:
    """Find separators in straight-line shell input without expanding any text."""
    operators = []
    nesting: list[str] = []
    quote = ""
    index = 0
    while index < len(command):
        char = command[index]
        pair = command[index:index + 2]
        previous = command[index - 1:index]
        index += 1
        if char == "\\" and quote != "'":
            index += 1
        elif quote:
            if char == quote:
                quote = ""
            elif quote == '"' and (pair == "$(" or char == "`"):
                return None
        elif char in {"'", '"'}:
            quote = char
        elif char == "(" or (char == "{" and previous == "$"):
            nesting.append(")" if char == "(" else "}")
        elif char in ")}":
            if not nesting or nesting.pop() != char:
                return None
        elif char in "{`":
            return None
        elif not nesting:
            if (char == "#" and (not previous or previous.isspace())) or (
                pair == "<<" and command[index:index + 2] != "<<" and previous != "<"
            ):
                # A comment or here-document makes the line structure uncertain.
                return None
            if pair in {"&&", "||", "|&"}:
                if pair == "|&" and previous == ">":
                    return None
                operators.append((index - 1, pair))
                index += 1
            elif char in ";\n" or (char == "|" and previous != ">"):
                operators.append((index - 1, char))
            elif char == "&" and pair != "&>" and previous not in {"<", ">"}:
                # Background jobs may not have completed at the prompt.
                return None
    return None if quote or nesting else operators


def _candidates(command: str) -> list[tuple[str, ...]]:
    command = command.strip()
    if (operators := _operators(command)) is None:
        return []
    groups: list[tuple[str, ...]] = []
    stages: list[str] = []
    start = 0
    for position, operator in [*operators, (len(command), "")]:
        stage = command[start:position].strip()
        start = position + len(operator)
        if not stage:
            if operator == "\n":
                continue
            return groups if not operator and not stages else []
        if stage.split(maxsplit=1)[0] in _COMPOUND:
            return []
        stages.append(stage)
        if operator in _PIPE:
            continue
        groups.append(tuple(stages))
        stages.clear()
        if operator in _SEPARATOR and command[start:].strip():
            groups.clear()
    return groups


def _kind(command: str | None, status: int) -> StageKind:
    if status == 0:
        return "success"
    if status == 141:
        return "broken_pipe"
    if status == 130:
        return "interrupted"
    if status == 1:
        executable = _executable(command)
        if executable in {"grep", "egrep", "fgrep", "rg"}:
            return "no_match"
        if executable in {"test", "[", "false", "diff", "cmp"}:
            return "predicate"
    return "failed"


def _expected_short_read(stages: tuple[PipelineStage, ...]) -> tuple[PipelineStage, ...]:
    return tuple(
        replace(stage, kind="broken_pipe")
        if stage.status == 1
        and stage.command in {"yes", "/usr/bin/yes", "/bin/yes"}
        and index + 1 < len(stages)
        and re.match(r"(?:/usr/bin/|/bin/)?head(?:\s|$)", stages[index + 1].command or "")
        else stage
        for index, stage in enumerate(stages)
    )


def collect_pipeline(
    command: str, exit_status: int, *, shell: Literal["bash", "zsh"], statuses: str, pipefail: bool,
) -> PipelineContext | None:
    candidates = _candidates(command)
    codes: tuple[int, ...] = ()
    if len(statuses) <= 4 * _STAGES_LIMIT and re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{1,3})*,?", statuses):
        parsed = tuple(int(code) for code in statuses.rstrip(",").split(","))
        if 2 <= len(parsed) <= _STAGES_LIMIT and all(code <= 255 for code in parsed):
            codes = parsed

    if codes:
        matches = [parts for parts in candidates if len(parts) == len(codes)]
        expected = next((code for code in reversed(codes) if code), 0) if pipefail else codes[-1]
        # A hook or trap can replace the native status vector before we see it.
        if len(matches) == 1 and expected == exit_status:
            stages = _expected_short_read(tuple(
                PipelineStage(part, code, _kind(part, code)) for part, code in zip(matches[0], codes)
            ))
        elif expected == exit_status:
            stages = tuple(PipelineStage(None, code, _kind(None, code)) for code in codes)
        else:
            codes = ()
    if not codes:
        if exit_status and len(candidates) == 1 and 2 <= len(candidates[0]) <= _STAGES_LIMIT:
            stages = tuple(PipelineStage(part, None, "unknown") for part in candidates[0])
        else:
            return None
    return PipelineContext(shell, exit_status, pipefail, stages)


def include_pipe_errors(pipeline: PipelineContext, output: str | None) -> PipelineContext:
    if not output or not (broken := set(_BROKEN_PIPE_OUTPUT.findall(output))):
        return pipeline
    names = [_executable(stage.command) for stage in pipeline.stages]
    return replace(pipeline, stages=tuple(
        replace(stage, kind="broken_pipe")
        if stage.kind == "failed" and names[index] in broken and names.count(names[index]) == 1
        else stage
        for index, stage in enumerate(pipeline.stages)
    ))


def _executable(command: str | None) -> str | None:
    if command:
        try:
            words = shlex.split(command.replace("\\\n", ""))
        except ValueError:
            return None
        if words:
            return words[0].rsplit("/", 1)[-1]
    return None


def pipeline_details(pipeline: PipelineContext) -> str:
    state = "on" if pipeline.pipefail else "off"
    lines = [f"Pipeline exit status {pipeline.exit_status} · {pipeline.shell} · pipefail {state}"]
    for index, stage in enumerate(pipeline.stages, 1):
        label = _STAGE_LABELS[stage.kind]
        exit_text = f"exit {stage.status} · {label}" if stage.status is not None else label
        lines.append(f"Stage {index} — {exit_text}\n{stage.command or 'Command text unavailable'}")
    if not pipeline.has_statuses:
        lines.append("The shell did not retain a reliable status for each stage.")
    return "\n".join(lines)
