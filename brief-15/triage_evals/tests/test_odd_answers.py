"""An answer that Bedrock does not take back costs at most its own trial, never the run.

The real live client, loop, recorder and replay over a service that refuses a conversation as Bedrock does. No AWS.
"""

from __future__ import annotations

import re

import pytest

from triage_agent.bedrock import LiveClient
from triage_evals import live, runs
from triage_evals.tests import conftest

HASH = conftest.HASH
pytestmark = pytest.mark.real_parts


class Refused(Exception):
    """The shape of botocore's ClientError."""

    def __init__(self, place: str):
        self.response = {"Error": {"Code": "ValidationException", "Message": f"The text field at {place} is not valid."},
                         "ResponseMetadata": {"HTTPStatusCode": 400}}


class Service:
    """Every trial reads the checks and proposes nothing_wrong. The first answer of the second trial has the text `odd` beside its
    tool call, and no conversation with a blank text or with this one is taken."""

    def __init__(self, odd: str):
        self.odd, self.trials = odd, 0

    def converse(self, **request) -> dict:
        for n, message in enumerate(request["messages"]):
            if any("text" in block and block["text"].strip() in ("", self.odd) for block in message["content"]):
                raise Refused(f"messages.{n}.content.0")
        batch_id = re.search(r"[0-9a-f]{16}", request["messages"][0]["content"][0]["text"])[0]
        if len(request["messages"]) == 1:
            self.trials += 1
            content = [{"text": self.odd}] if self.trials == 2 else []
            content.append({"toolUse": {"toolUseId": "u1", "name": "get_check_results", "input": {"batch_id": batch_id}}})
        else:
            content = [{"toolUse": {"toolUseId": "u2", "name": "submit_proposal", "input": {
                "batch_id": batch_id, "diagnosis": "nothing_wrong", "culprit_table": None, "culprit_column": None, "confidence": 0.5,
                "evidence_ids": [f"ev:dq:all@{batch_id}"], "action": "no_action", "summary": "Nothing is wrong."}}}]
        return {"output": {"message": {"role": "assistant", "content": content}}, "stopReason": "tool_use",
                "usage": {"inputTokens": 100, "outputTokens": 20}}


@pytest.mark.parametrize(("odd", "lost"), [("", 0), ("Bedrock refuses this for a reason of its own.", 1)])
def test_an_answer_that_bedrock_does_not_take_back_costs_at_most_its_own_trial(tmp_path, monkeypatch, capsys, odd, lost):
    conftest.small(monkeypatch)
    world = conftest.new_world(tmp_path)
    client = LiveClient(None, "eu-north-1", sleep=lambda seconds: None, runtime=Service(odd))
    folder = live.record_all(client, paths=world.paths, hasher=lambda: HASH, say=lambda text: None)

    trials, problems = runs.replay_trials(folder, world.tasks)
    assert problems == [] and len(trials) == len(world.tasks) * 3, "the run went on, and every trial replays"
    assert [trial["violations"] for trial in trials if trial["violations"]] == [["run_error:model_error"]] * lost
    step = runs.read_json(runs.trial_dir(folder, world.tasks[1].task_id, 1) / "step1.json")
    assert step["response"]["output"]["message"]["content"][0] == {"text": odd}, "the recording keeps the answer as it came"
    said = capsys.readouterr().err
    assert said.count("ValidationException") == lost and "messages.1" not in said
