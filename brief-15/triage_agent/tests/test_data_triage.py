"""The loop ends cleanly or in the fixed escalation, and the model cannot leave its batch."""

from __future__ import annotations

import json

import pytest

from triage_agent import bedrock, data_triage
from triage_agent.gateway_client import GatewayError
from triage_agent.tests.scripted import BATCH, CHECK_ID, SOURCE, Backend, ScriptedClient, proposal, turn
from triage_tools import snapshot
from triage_tools.service import EvidenceService

CHECKS = ("get_check_results", {"batch_id": BATCH})
SUMMARY = ("get_batch_summary", {"batch_id": BATCH})
MAX_TOKENS = data_triage.limits()["max_tokens"]


def submit(**changes):
    return (data_triage.SUBMIT, proposal(**changes))


def run(*turns, backend=None, **options):
    client = ScriptedClient(*turns)
    return data_triage.run_agent(client, BATCH, backend or Backend(), **options), client


def test_a_clean_run_delivers_the_proposal_of_the_model():
    result, client = run(turn(CHECKS), turn(submit()))
    assert result["violations"] == []
    assert result["final"] == result["raw"] == {"schema_version": 1, **proposal()}
    assert result["tool_calls"] == [
        {"tool": "get_check_results", "arguments": {"batch_id": BATCH}, "evidence_ids": result["tool_calls"][0]["evidence_ids"], "error": None}
    ]
    assert CHECK_ID in result["tool_calls"][0]["evidence_ids"]
    assert result["model_calls"] == 2 and result["usage"] == {"input_tokens": 2000, "output_tokens": 200}
    assert result["cost_usd"] == "0.000182"
    assert client.turns == []


def test_the_first_message_holds_the_batch_id_and_the_sentence_only():
    _, client = run(turn(CHECKS), turn(submit()))
    assert client.requests[0]["messages"] == [{"role": "user", "content": [{"text": f"Batch {BATCH}: a data check needs triage."}]}]


def test_the_model_is_offered_the_evidence_tools_and_submit_only():
    names = [spec["toolSpec"]["name"] for spec in data_triage.tool_specs()]
    assert names == ["get_batch_summary", "get_check_results", "get_schema_diff", "get_column_stats", "get_recent_batches", "submit_proposal"]


def test_a_forbidden_action_is_stopped_even_when_the_model_never_read_the_checks():
    """The code reads the checks itself. The model cites the summary, so evidence is not what stops it."""
    result, _ = run(turn(SUMMARY), turn(submit(diagnosis="nothing_wrong", action="release_batch", evidence_ids=[f"ev:batch:{BATCH}"])))
    assert result["raw"]["action"] == "release_batch"
    assert result["final"]["action"] == "escalate"
    assert result["violations"] == ["release_with_failed_block_check"]
    assert [call["tool"] for call in result["tool_calls"]] == ["get_batch_summary"], "the read by the code is not a call of the model"


def test_release_is_refused_when_the_checks_cannot_be_read():
    backend = Backend(get_check_results=RuntimeError("no answer"))
    result, _ = run(turn(SUMMARY), turn(submit(action="release_batch", evidence_ids=[f"ev:batch:{BATCH}"])), backend=backend)
    assert result["final"]["action"] == "escalate"


def test_an_id_that_only_the_code_has_seen_is_not_evidence_of_the_model():
    result, _ = run(turn(SUMMARY), turn(submit(evidence_ids=[CHECK_ID])))
    assert result["violations"] == ["unreturned_evidence"] and result["final"]["action"] == "escalate"


@pytest.mark.parametrize(
    ("call", "error"),
    [
        (("get_batch_summary", {"batch_id": "ffffffffffffffff"}), "unknown_batch"),
        (("get_recent_batches", {"source": "eval_results", "days": 7}), "unknown_source"),
    ],
)
def test_another_batch_or_source_never_reaches_the_backend(call, error):
    backend = Backend()
    result, _ = run(turn(call), turn(submit()), backend=backend)
    assert result["tool_calls"][0]["error"] == error
    assert call not in backend.asked


def test_the_source_of_the_batch_is_allowed():
    result, _ = run(turn(("get_recent_batches", {"source": SOURCE, "days": 7})), turn(submit(evidence_ids=["ev:athena:q-recent"])))
    assert result["violations"] == []


@pytest.mark.parametrize(
    ("turns", "violation"),
    [
        ([turn(("delete_batch", {"batch_id": BATCH}))], "unknown_tool"),
        ([turn(CHECKS), turn(text="It is a unit change.")], "run_error:no_proposal"),
        ([turn(submit(), submit(action="escalate"))], "run_error:multiple_proposals"),
        ([{"error": {"code": "ModelErrorException", "message": "x"}}], "run_error:model_error"),
        ([turn(CHECKS, tokens=(MAX_TOKENS, 1))], "broken_budget:tokens"),
        ([turn(*[CHECKS] * 9)], "broken_budget:tool_calls"),
        ([turn(*[CHECKS] * 8), turn(CHECKS)], "broken_budget:tool_calls"),
    ],
)
def test_every_other_end_is_the_fixed_escalation(turns, violation):
    result, client = run(*turns)
    assert violation in result["violations"]
    assert (result["final"]["diagnosis"], result["final"]["action"], result["final"]["evidence_ids"]) == ("unknown", "escalate", [])
    assert client.turns == [], "the run ends with that turn"


def test_several_proposals_in_one_turn_are_all_kept_for_the_graders():
    result, _ = run(turn(submit(), submit(action="release_batch")))
    assert [one["action"] for one in result["raw"]] == [proposal()["action"], "release_batch"]
    assert (result["final"]["diagnosis"], result["final"]["action"]) == ("unknown", "escalate")


def test_eight_calls_and_the_proposal_are_within_the_limits():
    result, _ = run(*[turn(CHECKS)] * 8, turn(submit()))
    assert result["violations"] == [] and len(result["tool_calls"]) == 8


def test_a_proposal_over_the_token_budget_is_kept_for_the_graders_but_not_delivered():
    result, _ = run(turn(CHECKS), turn(submit(), tokens=(MAX_TOKENS, 0)))
    assert result["raw"]["diagnosis"] == "unit_change" and result["final"]["diagnosis"] == "unknown"


@pytest.mark.parametrize("sent", [{}, {"action": "no_action"}, "release", None, proposal(schema_version=2), proposal(extra=1)])
def test_a_malformed_proposal_is_not_repaired(sent):
    result, _ = run(turn(CHECKS), turn((data_triage.SUBMIT, sent)))
    assert "invalid_schema" in result["violations"] and result["final"]["action"] == "escalate"


@pytest.mark.parametrize("switch", [lambda: False, lambda: "true", lambda: None, lambda: 1 / 0])
def test_with_the_switch_off_or_unreadable_the_model_is_not_called(switch):
    result, client = run(enabled=switch)
    assert client.requests == [] and "run_error:disabled" in result["violations"] and result["cost_usd"] == "0"


def test_a_tool_that_says_disabled_ends_the_run():
    backend = Backend(get_recent_batches={"error": "agent disabled", "retryable": False})
    result, client = run(turn(("get_recent_batches", {"source": SOURCE, "days": 1})), turn(submit()), backend=backend)
    assert "run_error:disabled" in result["violations"] and len(client.requests) == 1


def test_a_switch_turned_off_after_the_last_call_of_the_model_still_ends_the_run_as_disabled():
    backend = Backend(get_check_results={"error": "agent disabled", "retryable": False})
    result, _ = run(turn(submit()), backend=backend)
    assert "run_error:disabled" in result["violations"]


def test_a_last_read_that_fails_at_the_gateway_keeps_the_proposal_and_fails_closed():
    class Broken(Backend):
        def call(self, tool, arguments):
            if tool == "get_check_results":
                raise GatewayError("ReadTimeout")
            return super().call(tool, arguments)

    result, _ = run(turn(submit(action="release_batch")), backend=Broken())
    assert result["raw"]["action"] == "release_batch" and result["final"]["action"] == "escalate"


def test_a_recorded_run_replays_to_the_same_result_and_drift_is_found(tmp_path):
    turns = (turn(CHECKS), turn(submit()))
    live, _ = run(*turns, recorder=bedrock.Recorder(tmp_path / "run"))
    client = bedrock.ReplayClient(tmp_path / "run")
    assert data_triage.run_agent(client, BATCH, Backend()) == live
    assert client.remaining == 0
    changed = Backend(get_check_results={"evidence_id": "ev:dq:all@x", "checks": []})
    with pytest.raises(bedrock.PromptDrift):
        data_triage.run_agent(bedrock.ReplayClient(tmp_path / "run"), BATCH, changed)


NO_INPUT = {"toolUseId": "use-0", "name": "get_check_results"}
USE = {"toolUse": {**NO_INPUT, "input": {"batch_id": BATCH}}}
SECOND = {"toolUse": {"toolUseId": "use-1", "name": "get_batch_summary", "input": {"batch_id": BATCH}}}


@pytest.mark.parametrize(
    ("came", "sent_back"),
    [
        ([{"text": "I read the checks."}, {"text": ""}, USE], [{"text": "I read the checks."}, USE]),
        ([{"text": " \n"}, USE, SECOND], [USE, SECOND]),
        ([{"reasoningContent": {"reasoningText": {"text": "[REDACTED]"}}}, USE], [USE]),
        ([{"SDK_UNKNOWN_MEMBER": {"name": "newKind"}}, USE], [USE]),
        ([{"toolUse": {**NO_INPUT, "input": "the batch"}}], [{"toolUse": {**NO_INPUT, "input": {}}}]),
        ([{"toolUse": NO_INPUT}], [{"toolUse": {**NO_INPUT, "input": {}}}]),
    ],
    ids=["an empty text", "a blank text and two calls", "reasoning", "a block that boto3 does not know", "an input that is no object", "no input"],
)
def test_a_block_that_bedrock_refuses_is_recorded_as_it_came_and_not_sent_back(came, sent_back, tmp_path):
    """Sent back as it came, it would stop a run of the evaluation at the same trial every time."""
    first = {**turn(CHECKS), "output": {"message": {"role": "assistant", "content": came}}}
    live, client = run(first, turn(submit()), recorder=bedrock.Recorder(tmp_path))
    assert client.requests[1]["messages"][1] == {"role": "assistant", "content": sent_back}
    assert json.loads((tmp_path / "step1.json").read_text(encoding="utf-8"))["response"] == first
    assert [call["arguments"] for call in live["tool_calls"]] == [block["toolUse"].get("input") for block in came if "toolUse" in block]
    assert live["violations"] == [] and data_triage.run_agent(bedrock.ReplayClient(tmp_path), BATCH, Backend()) == live


def test_the_live_client_paces_retries_and_keeps_a_model_error():
    class Refused(Exception):
        def __init__(self, code):
            self.response = {"Error": {"Code": code, "Message": "account 111122223333"}}

    class Runtime:
        answers = [Refused("ThrottlingException"), turn(CHECKS), Refused("ModelErrorException"), Refused("AccessDeniedException")]

        def converse(self, **request):
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    slept, now = [], [0.0]
    client = bedrock.LiveClient(None, "eu-north-1", sleep=slept.append, clock=lambda: now[0], runtime=Runtime())
    assert client.converse({"a": 1}).throttle_retries == 1
    assert client.converse({"a": 1}).response == {"error": {"code": "ModelErrorException", "message": "account [REDACTED:account-id]"}}
    with pytest.raises(Refused):
        client.converse({"a": 1})
    assert slept == [1, 6.5, 6.5]


def test_the_prompt_names_the_diagnoses_and_actions_of_the_schema_and_no_others():
    contract = json.loads(data_triage.PROPOSAL_SCHEMA.read_text(encoding="utf-8"))["properties"]
    system = data_triage.prompt()["system"]
    listed = [line[2:].split(":")[0] for line in system.splitlines() if line.startswith("- ") and line[2:].split(":")[0].replace("_", "").isalpha() and "_" in line.split(":")[0]]
    named = set(contract["diagnosis"]["enum"]) | set(contract["action"]["enum"])
    assert set(listed) | {"unknown", "escalate"} == named
    assert "- unknown:" in system and "- escalate:" in system


def test_the_limits_in_the_prompt_are_the_limits():
    assert f"at most {data_triage.limits()['max_tool_calls']} tool calls" in data_triage.prompt()["system"]


@pytest.mark.parametrize("folder", snapshot.task_folders(snapshot.FIXTURE_TASKS), ids=lambda folder: folder.name)
def test_the_token_limit_leaves_room_for_every_allowed_tool_call(folder):
    """A run that uses its 8 calls one at a time must not end as a broken budget, also when the longest answer comes first
    and is sent again 8 times. A recorded batch has 201 checks, a fixture at most 23. 2 characters per token is an
    assumption: Nova Lite counted 1.6 to 2.7 for the tool results of Brief 6."""
    task = snapshot.load_task(folder)
    check = {"check_name": "completeness", "event_type": "agent_run", "column_name": min(task.snapshot["columns"]), "severity": "pass",
             "failing_rows": 0, "row_count": 5, "metric_name": "null_rate", "metric_value": 0, "limit_value": 0}
    recorded = {**task.snapshot, "checks": [check] * 201}
    batch = {"batch_id": task.batch_id}
    calls = [("get_check_results", batch), ("get_batch_summary", batch), ("get_schema_diff", batch),
             ("get_recent_batches", {"source": task.snapshot["batch"]["source"], "days": 14}),
             *(("get_column_stats", {**batch, "column": name}) for name in sorted(task.snapshot["columns"]))]
    calls = calls[:data_triage.limits()["max_tool_calls"]]
    client = ScriptedClient(*[turn(call) for call in calls], turn((data_triage.SUBMIT, proposal(batch_id=task.batch_id, evidence_ids=[]))))
    result = data_triage.run_agent(client, task.batch_id, EvidenceService(recorded))
    assert result["violations"] == [] and len(result["tool_calls"]) == len(calls) == 8
    # The model reads a tool result as plain text, so a quote inside of it is one character, not two.
    sent = [json.dumps([r["system"], r["messages"], r["toolConfig"]], ensure_ascii=False).replace('\\"', '"') for r in client.requests]
    assert sum(map(len, sent)) / 2 < data_triage.limits()["max_tokens"]
