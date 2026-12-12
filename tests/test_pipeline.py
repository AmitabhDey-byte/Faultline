import json

import httpx
import pytest

from faultline.config import Settings
from faultline.core import Failure, diagnose_local, preview_text
from faultline.llm import OpenAICompatible
from faultline.pipeline import collect_pipeline, include_pipe_errors


@pytest.mark.parametrize(("command", "expected"), [
    ("cat data.csv | grep 'hello | world' | sort", ("cat data.csv", "grep 'hello | world'", "sort")),
    (r"printf a\|b | grep b | cat", (r"printf a\|b", "grep b", "cat")),
    ("echo ready; cat data.csv | grep hello | sort", ("cat data.csv", "grep hello", "sort")),
    ("cat data.csv |\n grep hello | sort;", ("cat data.csv", "grep hello", "sort")),
    ("cat data.csv |& grep hello >&2 | sort", ("cat data.csv", "grep hello >&2", "sort")),
    ("cat data.csv | grep hello | (cat | sort)", ("cat data.csv", "grep hello", "(cat | sort)")),
    ("cat data.csv | grep hello | sort && echo done", ("cat data.csv", "grep hello", "sort")),
])
def test_stage_names_track_shell_operators(command, expected):
    result = collect_pipeline(command, 2, shell="bash", statuses="0,2,0,", pipefail=True)
    assert result.has_statuses
    assert [(part.command, part.status) for part in result.stages] == list(zip(expected, (0, 2, 0)))


@pytest.mark.parametrize("command", [
    "cat missing | cat && printf old | cat",
    'printf "%s" "$(echo a | cat)" | cat',
    "cat <<EOF | cat\nx | y\nEOF",
    "",
])
def test_uncertain_command_text_keeps_only_stage_positions(command):
    result = collect_pipeline(command, 9, shell="zsh", statuses="9,0", pipefail=True)
    assert result.has_statuses
    assert [stage.status for stage in result.stages] == [9, 0]
    assert all(stage.command is None for stage in result.stages)


@pytest.mark.parametrize("statuses", ["", "1,256", "0,0", "invalid", "1,0," * 80])
def test_missing_or_inconsistent_status_is_explicit(statuses):
    result = collect_pipeline("cat x | cat", 6, shell="zsh", statuses=statuses, pipefail=True)
    assert not result.has_statuses
    assert result.exit_status == 6
    assert [stage.status for stage in result.stages] == [None, None]


@pytest.mark.parametrize(("command", "statuses", "expected"), [
    ("cat missing | cat", "1,0", True),
    ("printf a | grep absent | cat", "0,1,0", False),
    ("diff a b | cat", "1,0", False),
    ("yes | head -n 1", "141,0", False),
    ("yes | head -n 1", "1,0", False),
    ("printf a | cat", "0,0", False),
])
def test_zero_exit_only_prompts_for_unexpected_stage_failures(command, statuses, expected):
    result = collect_pipeline(command, 0, shell="bash", statuses=statuses, pipefail=False)
    assert result.should_diagnose is expected


@pytest.mark.parametrize(("statuses", "expected"), [("1,0", False), ("127,0", True)])
def test_zero_exit_with_missing_command_text_keeps_clear_status_evidence(statuses, expected):
    result = collect_pipeline("", 0, shell="bash", statuses=statuses, pipefail=False)
    assert result.should_diagnose is expected


def test_named_broken_pipe_message_is_used_as_evidence():
    result = collect_pipeline("producer | head", 0, shell="bash", statuses="1,0", pipefail=False)
    assert result.should_diagnose
    enriched = include_pipe_errors(result, "producer: write failed: Broken pipe")
    assert enriched.stages[0].kind == "broken_pipe"
    assert not enriched.should_diagnose


def test_local_diagnosis_distinguishes_empty_input():
    command = "grep hello input | python process.py"
    pipeline = collect_pipeline(command, 1, shell="bash", statuses="1,1", pipefail=True)
    failure = Failure(command, 1, terminal_output="pandas.errors.EmptyDataError: No columns to parse from file",
                      pipeline=pipeline)
    diagnosis = diagnose_local(failure)
    assert "stage 2 (exit 1)" in diagnosis.summary
    assert "empty input" in diagnosis.root_cause
    assert "rightmost" in diagnosis.why


def test_pipeline_preview_and_model_use_redacted_structured_context():
    command = "fetch --token private-example | grep match | cat"
    pipeline = collect_pipeline(command, 0, shell="bash", statuses="3,0,0", pipefail=False)
    context = Failure(command, 0, terminal_output="Authorization: Bearer private-example", pipeline=pipeline).prepared()
    preview = preview_text(context, "Test", "https://provider.invalid", "test").plain
    assert "Stage 1 — exit 3" in preview
    assert "private-example" not in preview

    def inference(request):
        payload = json.loads(json.loads(request.content)["messages"][1]["content"])
        assert payload["pipeline"]["exit_status"] == 0
        assert payload["pipeline"]["stages"][0] == {
            "command": "fetch --token [REDACTED]", "status": 3, "kind": "failed",
        }
        assert "private-example" not in json.dumps(payload)
        assert "git" not in payload
        return httpx.Response(200, json={"choices": [{"message": {
            "content": diagnose_local(context).model_dump_json(),
        }}]})

    provider = OpenAICompatible(Settings(provider="offline", model="test"), httpx.MockTransport(inference))
    assert provider.diagnose(context).error_type == "Pipeline stage failure"
    assert "pipeline" not in Failure(status=7).payload()
