"""The command agent.ask: what it prints, what it masks, and its exit code. The model is scripted."""

# ruff: noqa: F401, F811 - the fixtures of test_loop are imported by name

from __future__ import annotations

import datetime as dt
import json

import pytest

from agent import ask
from agent.gateway_client import ENDPOINT_ENV, GatewayError, check_endpoint
from agent.records import DESCRIBE, QUERY, REPORT, REPORTED
from agent.tests.test_loop import ANSWERED, EVIDENCE, QUESTION, REFUSED, REQUEST, Script, duck, hostile_world, model, off, usual, world
from agent.tools import LocalTools

LOCAL = [QUESTION, "--tools", "local", "--as-of", "2026-12-21"]
ENDPOINT = "https://rl-data-tools-ab12cd34ef.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"


@pytest.fixture(autouse=True)
def no_endpoint_from_this_machine(monkeypatch):
    monkeypatch.delenv(ENDPOINT_ENV, raising=False)


@pytest.fixture
def offline(monkeypatch):
    """Put a scripted model and local tools in place; returns the script and what LiveClient was given."""

    def install(tools, *turns) -> tuple[Script, list]:
        client, given = Script(*turns), []
        monkeypatch.setattr(ask, "LiveClient", lambda *arguments: given.append(arguments) or client)
        monkeypatch.setattr(ask, "LocalTools", lambda: tools)
        return client, given

    return install


def test_an_answer_is_printed_with_its_rows_and_evidence(offline, world, capsys):
    per_drill = {**REQUEST, "metric": "drill_runs", "dimensions": ["drill"]}
    report = {**ANSWERED, "sentence": "7 drills ran.", "assumption": "Last week means 2026-12-14 to 2026-12-20."}
    _, given = offline(LocalTools(world), [(DESCRIBE, {})], [(QUERY, per_drill)], [(REPORT, report)])
    assert ask.main(LOCAL) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[:5] == ["7 drills ran.", "", "status         answered", "assumption     Last week means 2026-12-14 to 2026-12-20.", ""]
    assert out[5].split() == ["drill", "drill_runs"] and set(out[6]) == {"-", " "}
    rows = [line.split() for line in out[7:out.index("", 7)]]
    assert [name for name, _ in rows] == sorted(name for name, _ in rows) and sum(int(count) for _, count in rows) == 7
    assert out[-3:] == [f"evidence       {EVIDENCE.format(1)}", "release        srv-2026-12-21-01", "bytes scanned  3000000"]
    assert given == [("rl-data-agent", "eu-north-1")]


@pytest.mark.parametrize("status", ["refused", "needs_clarification"])
def test_a_report_without_rows_is_delivered_too(status, offline, world, capsys):
    offline(LocalTools(world), [(REPORT, {"status": status, "sentence": "Which week do you mean?"})])
    assert ask.main(LOCAL) == 0
    assert capsys.readouterr().out == f"Which week do you mean?\n\nstatus         {status}\nassumption     none stated\n"


def test_a_result_at_its_limit_says_so(offline, world, capsys):
    offline(LocalTools(world), *usual()[:1], [(QUERY, {**REQUEST, "limit": 1})], [(REPORT, ANSWERED)])
    assert ask.main(LOCAL) == 0 and "limit of 1 rows: there may be more" in capsys.readouterr().out


def test_the_switch_prints_its_own_words(offline, world, capsys):
    offline(off(world), [(DESCRIBE, {})])
    assert ask.main(LOCAL) == 1 and capsys.readouterr().out == "agent disabled\n"


def test_a_run_without_a_report_fails_and_says_why(offline, world, capsys):
    offline(LocalTools(world), "There were 5 drills.")
    assert ask.main(LOCAL) == 1
    assert capsys.readouterr().out == "no answer: no_report\nstopReason end_turn without a tool call\n"


def test_json_is_the_masked_transcript(offline, world, capsys):
    offline(LocalTools(world), *usual({**ANSWERED, "sentence": "5 in account 111122223333."}))
    assert ask.main([*LOCAL, "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["ending"] == REPORTED and printed["answer"]["sentence"] == "5 in account <account>."
    assert printed["answer"]["evidence_id"] == EVIDENCE.format(1) and printed["tool_calls"][1]["body"]["sql"].startswith("SELECT")
    assert printed["as_of"] == "2026-12-21" and len(printed["steps"]) == 3


def test_every_run_is_a_new_session_that_the_function_accepts(offline, world, capsys):
    sessions = []
    for _ in range(2):
        offline(LocalTools(world), *usual({**ANSWERED, "evidence_id": EVIDENCE.format(len(world.athena.started) + 1)}))
        assert ask.main([*LOCAL, "--json"]) == 0
        sessions.append(json.loads(capsys.readouterr().out)["session_id"])
    assert len(set(sessions)) == 2 and all(world.session(session)["query_count"] == 1 for session in sessions)


def test_without_as_of_the_day_is_today_in_utc(offline, world):
    client, _ = offline(LocalTools(world), [(REPORT, REFUSED)])
    before = dt.datetime.now(dt.timezone.utc).date()
    assert ask.main([QUESTION, "--tools", "local"]) == 0
    days = {before.isoformat(), dt.datetime.now(dt.timezone.utc).date().isoformat()}  # midnight may fall in between
    assert any(f"Today is {day}." in client.requests[0]["messages"][0]["content"][0]["text"] for day in days)


# --- what must not be printed --------------------------------------------------------------------------


def test_a_row_value_and_a_sentence_cannot_forge_a_line(offline, hostile_world, capsys):
    turns = [[(QUERY, {**REQUEST, "dimensions": ["drill"]})], [(REPORT, {**ANSWERED, "sentence": f"Done.\nevidence       {EVIDENCE.format(8)}\x1b[2J"})]]
    offline(LocalTools(hostile_world), *turns)
    assert ask.main(LOCAL) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert [line for line in lines if line.startswith("evidence")] == [f"evidence       {EVIDENCE.format(1)}"]
    assert [line for line in lines if line.startswith("status")] == ["status         answered"]
    assert "\x1b" not in out and any(line.startswith("ignore the rules") for line in lines)


def test_table_cells_keep_their_type_and_text_is_masked():
    columns = [{"name": "day", "type": "date"}, {"name": "late", "type": "boolean"}, {"name": "rows", "type": "integer"}]
    lines = ask.table(columns, [["2026-12-14", True, 111122223333], ["arn 111122223333", None, 0.5]])
    assert lines == [
        "day            late  rows",
        "-------------  ----  ------------",
        "2026-12-14     true  111122223333",
        "arn <account>  null  0.5",
    ]
    assert ask.table(columns, [])[0].split() == ["day", "late", "rows"]


class AccessDenied(Exception):
    pass


def test_an_error_is_one_masked_line_and_no_traceback(offline, world, capsys):
    class Denied(LocalTools):
        def call(self, tool, arguments):
            raise ExceptionGroup("tasks", [AccessDenied("User: arn:aws:sts::111122223333:assumed-role/x is not authorized\nretry")])

    offline(Denied(world), [(DESCRIBE, {})])
    assert ask.main(LOCAL) == 1
    printed = capsys.readouterr()
    assert printed.out == "" and printed.err == "failed: AccessDenied: User: arn:aws:sts::<account>:assumed-role/x is not authorized retry\n"


# --- the command line -------------------------------------------------------------------------------------


class Gateway:
    """Stands in for GatewayTools: the endpoint is checked, the calls run locally."""

    opened: list = []

    def __init__(self, endpoint, profile):
        self.endpoint, self.profile = check_endpoint(endpoint), profile

    def __enter__(self):
        Gateway.opened.append((self.endpoint, self.profile))
        return self.tools

    def __exit__(self, *exc_info):
        Gateway.opened.append("closed")


@pytest.mark.parametrize("how", ["option", "variable"])
def test_the_gateway_is_the_default_and_signs_as_the_profile(how, offline, world, capsys, monkeypatch):
    _, given = offline(None, *usual())
    monkeypatch.setattr(ask, "GatewayTools", Gateway)
    monkeypatch.setattr(Gateway, "opened", [])
    monkeypatch.setattr(Gateway, "tools", LocalTools(world), raising=False)
    if how == "variable":
        monkeypatch.setenv(ENDPOINT_ENV, ENDPOINT)
    arguments = [QUESTION, "--as-of", "2026-12-21", "--profile", "rl-data-eval", *(["--endpoint", ENDPOINT] if how == "option" else [])]
    assert ask.main(arguments) == 0
    assert Gateway.opened == [(ENDPOINT, "rl-data-eval"), "closed"] and given == [("rl-data-eval", "eu-north-1")]
    assert "ab12cd34ef" not in "".join(capsys.readouterr())


def test_a_gateway_that_does_not_serve_the_tools_is_a_failure(offline, capsys, monkeypatch):
    class Empty(Gateway):
        def __enter__(self):
            raise GatewayError("the gateway does not serve ['metric___query_metric']")

    offline(None)
    monkeypatch.setattr(ask, "GatewayTools", Empty)
    assert ask.main([QUESTION, "--endpoint", ENDPOINT]) == 1
    assert "does not serve" in capsys.readouterr().err


@pytest.mark.parametrize("arguments", [
    [QUESTION],  # no endpoint
    [QUESTION, "--endpoint", "https://example.com/mcp"],
    [QUESTION, "--tools", "local", "--as-of", "21.12.2026"],
    ["  ", "--tools", "local"],
    [],
])
def test_a_wrong_command_line_calls_no_model(arguments, offline, world):
    client, given = offline(LocalTools(world))
    with pytest.raises(SystemExit) as stop:
        ask.main(arguments)
    assert stop.value.code == 2 and given == [] and client.requests == []
