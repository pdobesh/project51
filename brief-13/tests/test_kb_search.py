"""The owner's search tool, with a fake Lambda client."""

from __future__ import annotations

import io
import json

import pytest

from tools import kb_search

RESULT = {
    "evidence_id": "ev:chunk:c1@v3",
    "chunk_id": "c1",
    "doc_id": "project44/runbooks/backup-too-old.md",
    "doc_type": "runbook",
    "heading_path": ["BackupTooOld", "Fix"],
    "distance": 0.25,
    "text": "Start the timer.\n\x1b[31mred\u202e" + "x" * 500,
}


class Lambda:
    def __init__(self, answer: dict, **extra: str) -> None:
        self.answer, self.extra, self.requests = answer, extra, []

    def invoke(self, **request):
        self.requests.append(request)
        return {"Payload": io.BytesIO(json.dumps(self.answer).encode()), **self.extra}


def test_results_are_shown_in_order_without_control_characters(capsys):
    client = Lambda({"status": "ok", "index_version": 3, "results": [RESULT, {**RESULT, "doc_id": "second.md"}]})
    assert kb_search.main(["--profile", "x", "backup timer stopped", "--doc-type", "runbook"], client) == 0
    out = capsys.readouterr().out
    assert out.index("1. project44/runbooks/backup-too-old.md") < out.index("2. second.md")
    assert "index v3, 2 results" in out and "ev:chunk:c1@v3" in out and "BackupTooOld > Fix" in out
    assert "\x1b" not in out and "\u202e" not in out
    assert max(map(len, out.splitlines())) <= kb_search.SHOWN_CHARS + 3
    (request,) = client.requests
    assert request["FunctionName"] == "rl-data-fn-kb-search"
    assert json.loads(request["Payload"]) == {"query": "backup timer stopped", "k": 5, "doc_type": "runbook"}


def test_json_keeps_the_whole_answer(capsys):
    answer = {"status": "ok", "index_version": 3, "results": [RESULT]}
    assert kb_search.main(["--profile", "x", "--json", "q"], Lambda(answer)) == 0
    assert json.loads(capsys.readouterr().out) == answer


@pytest.mark.parametrize(
    ("client", "shown"),
    [
        (Lambda({"status": "disabled", "message": "kb disabled"}), "disabled: kb disabled"),
        (Lambda({"errorType": "Sandbox.Timedout", "errorMessage": "x"}, FunctionError="Unhandled"), "Sandbox.Timedout"),
    ],
)
def test_no_answer_is_a_failure(client, shown, capsys):
    assert kb_search.main(["--profile", "x", "q"], client) == 1
    assert shown in capsys.readouterr().out


def test_the_profile_has_to_be_named():
    with pytest.raises(SystemExit):
        kb_search.main(["q"], Lambda({}))
