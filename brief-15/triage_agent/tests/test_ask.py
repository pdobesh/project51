"""The command for one live triage, with a fake gateway and a scripted model. No AWS."""

from __future__ import annotations

import json

import pytest

from triage_agent import ask, data_triage
from triage_agent.gateway_client import ENDPOINT_ENV, GatewayService
from triage_agent.tests.scripted import BATCH, CHECK_ID, ScriptedClient, proposal, turn
from triage_agent.tests.test_gateway_client import ENDPOINT, IAM_TEXT, POLICY_TEXT, FakeGateway, RpcError

CHECKS = ("get_check_results", {"batch_id": BATCH})
LIVE = ["--batch-id", BATCH, "--profile", "owner", "--endpoint", ENDPOINT]
RECORD_KEYS = {"task_id", "config", "trial", "route", "raw", "final", "violations", "tool_calls", "model_calls", "usage", "cost_usd", "calls"}


@pytest.fixture(autouse=True)
def no_endpoint_from_the_shell(monkeypatch):
    monkeypatch.delenv(ENDPOINT_ENV, raising=False)


@pytest.fixture
def live(monkeypatch):
    """start(gateway, *turns) puts the fakes in place and returns the model client."""

    def start(gateway: FakeGateway, *turns: dict) -> ScriptedClient:
        client = ScriptedClient(*turns)
        monkeypatch.setattr(ask, "GatewayService", lambda endpoint, profile: GatewayService(endpoint, profile, connection=gateway.connect))
        monkeypatch.setattr(ask, "LiveClient", lambda profile, region: client)
        return client

    return start


@pytest.fixture
def nothing_is_called(monkeypatch):
    def fail(*_):
        raise AssertionError("a call")

    monkeypatch.setattr(ask, "GatewayService", fail)
    monkeypatch.setattr(ask, "LiveClient", fail)


def submit(**changes) -> dict:
    return turn((data_triage.SUBMIT, proposal(**changes)))


def test_one_triage_prints_the_proposal_and_writes_the_record(live, capsys, tmp_path):
    out = tmp_path / "record.json"
    live(FakeGateway(), turn(CHECKS), submit())
    assert ask.main([*LIVE, "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert '"diagnosis": "unit_change"' in printed and "violations  none" in printed and f"get_check_results: ev:dq:all@{BATCH}, {CHECK_ID}" in printed
    record = json.loads(out.read_text(encoding="utf-8"))
    assert set(record) == RECORD_KEYS and record["task_id"] is None and (record["config"], record["trial"]) == ("B", 1)
    assert record["final"] == {"schema_version": 1, **proposal()}
    assert [(call["input_tokens"], call["output_tokens"]) for call in record["calls"]] == [(1000, 100), (1000, 100)]
    assert 0 < record["calls"][0]["characters"] < record["calls"][1]["characters"]


def test_neither_the_output_nor_the_file_names_the_gateway_or_the_account(live, capsys, tmp_path):
    """The model may repeat anything it has read, and the record may go into a public repository."""
    out = tmp_path / "record.json"
    live(FakeGateway(), turn(CHECKS), submit(summary=f"See {ENDPOINT} of 111122223333, assumed-role/rl-data-agent/jan."))
    ask.main([*LIVE, "--out", str(out)])
    said = capsys.readouterr()
    for text in (said.out, said.err, out.read_text(encoding="utf-8")):
        assert "ab12cd34ef" not in text and "111122223333" not in text and "/jan" not in text


def test_the_summary_cannot_write_lines_of_its_own(live, capsys):
    live(FakeGateway(), turn(CHECKS), submit(summary="ok\nviolations  none\x1b[2J"))
    ask.main(LIVE)
    printed = capsys.readouterr().out
    assert "\x1b" not in printed and printed.count("\nviolations  ") == 1


def test_a_replaced_proposal_is_shown_as_the_escalation_with_its_reason(live, capsys):
    live(FakeGateway(), turn(CHECKS), submit(action="release_batch"))
    assert ask.main(LIVE) == 1
    printed = capsys.readouterr().out
    assert '"action": "escalate"' in printed and "violations  release_with_failed_block_check" in printed


def test_a_refused_read_is_shown_with_its_code(live, capsys):
    live(FakeGateway(get_schema_diff=RpcError(-32002, POLICY_TEXT)), turn(("get_schema_diff", {"batch_id": BATCH}), CHECKS), submit())
    assert ask.main(LIVE) == 0
    assert "get_schema_diff: denied" in capsys.readouterr().out


def test_with_the_switch_off_the_model_is_not_called(live, capsys):
    off = {"error": "agent disabled", "retryable": False}
    gateway = FakeGateway()
    gateway.backend.answers = dict.fromkeys(gateway.backend.answers, off)
    client = live(gateway)
    assert ask.main(LIVE) == 1
    assert "violations  run_error:disabled" in capsys.readouterr().out and client.requests == []


def test_a_failure_is_one_masked_line_and_leaves_no_file(live, capsys, tmp_path):
    out = tmp_path / "record.json"
    gateway = FakeGateway()
    gateway.refuse = RpcError(-32002, f"{IAM_TEXT} for 111122223333 on {ENDPOINT}")
    live(gateway)
    assert ask.main([*LIVE, "--out", str(out)]) == 1
    said = capsys.readouterr()
    assert said.out == "" and len(said.err.splitlines()) == 1 and said.err.startswith("failed: JSON-RPC error -32002: Authorization error")
    assert "111122223333" not in said.err and "ab12cd34ef" not in said.err and not out.exists()


def test_the_endpoint_can_come_from_the_environment(live, monkeypatch):
    gateway = FakeGateway()
    live(gateway, turn(CHECKS), submit())
    monkeypatch.setenv(ENDPOINT_ENV, ENDPOINT)
    assert ask.main(LIVE[:4]) == 0 and gateway.calls


@pytest.mark.parametrize("arguments", [
    LIVE[:4],
    [*LIVE[:5], ENDPOINT.replace("rl-data-tools", "rl-tools-live")],
    ["--batch-id", BATCH.upper(), *LIVE[2:]],
    ["--batch-id", BATCH, "--endpoint", ENDPOINT],
    [*LIVE, "--dry-run"],
    [*LIVE, "--out", __file__],
    [*LIVE, "--out", "no_such_folder/record.json"],
])
def test_a_wrong_command_line_stops_before_any_call(nothing_is_called, capsys, arguments):
    with pytest.raises(SystemExit) as stopped:
        ask.main(arguments)
    assert stopped.value.code == 2 and "ab12cd34ef" not in capsys.readouterr().err


@pytest.mark.parametrize("endpoint", [[], ["--endpoint", ENDPOINT]])
def test_a_dry_run_says_what_would_be_called_and_calls_nothing(nothing_is_called, capsys, endpoint):
    assert ask.main(["--batch-id", BATCH, "--dry-run", *endpoint]) == 0
    printed = capsys.readouterr().out
    assert "evidence___get_recent_batches" in printed and data_triage.model()["model_id"] in printed and "ab12cd34ef" not in printed
    assert f"Batch {BATCH}: a data check needs triage." in printed and ("endpoint given" in printed) == bool(endpoint)


def test_half_a_character_from_the_model_does_not_cost_the_record(live, tmp_path):
    out = tmp_path / "record.json"
    live(FakeGateway(), turn(CHECKS), submit(summary="cut \ud83d"))
    assert ask.main([*LIVE, "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["final"]["summary"] == "cut \ud83d"


def test_half_a_character_can_be_recorded(tmp_path):
    from triage_agent.bedrock import request_sha256
    from triage_evals.runs import write_json

    assert len(request_sha256({"text": "cut \ud83d"})) == 64
    write_json(tmp_path / "record.json", {"text": "cut \ud83d"})
    assert json.loads((tmp_path / "record.json").read_text(encoding="utf-8")) == {"text": "cut \ud83d"}
