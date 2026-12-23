"""The function rl-data-tool-evidence with fakes: the switch first, then the tool, the queries and the answer, and one
log line that says nothing about the data."""

from __future__ import annotations

import datetime as dt
import json
import sys
from types import ModuleType, SimpleNamespace

import pytest

from gateway.functions.evidence import handler, switch
from gateway.tests.test_sections import CONTRACT, MemoryReader, own, rows_of, secret
from triage_tools import athena_reader, event_contract, readers, service, snapshot, vocabulary
from triage_tools.tests.helpers import evidence

ACCOUNT = "111122223333"
DISABLED = {"error": "agent disabled", "retryable": False}
UNAVAILABLE = {"error": "unavailable", "retryable": True}


class ClientError(Exception):
    """Shaped like botocore's: a code, and a text that must never leave the function."""

    def __init__(self, code: str):
        super().__init__(f"An error occurred ({code}) in account {ACCOUNT}")
        self.response = {"Error": {"Code": code}}


class FakeSSM:
    def __init__(self, enabled: str | None = "true"):
        self.enabled, self.fail, self.calls = enabled, False, 0

    def get_parameters(self, Names):  # noqa: N803 - the AWS argument name
        self.calls += 1
        assert Names == ["/rl/data/agent/enabled"], "the role allows this parameter only"
        if self.fail:
            raise ClientError("AccessDeniedException")
        return {"Parameters": [] if self.enabled is None else [{"Name": Names[0], "Value": self.enabled}]}


def context(name: object, seconds: float = 60.0) -> SimpleNamespace:
    return SimpleNamespace(client_context=SimpleNamespace(custom={"bedrockAgentCoreToolName": name}),
                           get_remaining_time_in_millis=lambda: int(seconds * 1000))


class World:
    """The function over the rows of one hand-made task, at the moment of that task."""

    def __init__(self, name: str = "t904", enabled: str | None = "true"):
        self.value = evidence(name)
        self.rows, self.ssm, self.clock = rows_of(self.value), FakeSSM(enabled), 1000.0
        self.readers: list[MemoryReader] = []
        self.deps = handler.Dependencies(
            switch=switch.Switch(lambda: self.ssm, lambda: self.clock), contract=CONTRACT, window_seconds=480,
            reader=self._reader, now=lambda: dt.datetime.fromisoformat(self.value["as_of"]) + dt.timedelta(microseconds=400_000))

    def _reader(self, remaining, query_ids):
        self.remaining = remaining
        self.readers.append(MemoryReader(self.rows, query_ids))
        return self.readers[-1]

    def call(self, tool: str, arguments: object) -> dict:
        return handler.serve(arguments, context(f"evidence___{tool}"), self.deps)

    def ask(self, tool: str, **more) -> dict:
        return self.call(tool, own(self.value, tool, **more))


def log_lines(capsys) -> list[dict]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


# --- the answers ------------------------------------------------------------------------------------------------


def test_every_answer_is_the_one_of_a_replay():
    world = World("t906")
    for tool, arguments, expected in snapshot.every_call(world.value):
        assert world.call(tool, arguments) == expected, (tool, arguments)


def test_as_of_is_the_time_of_the_call():
    world = World("t903")
    assert world.ask("get_recent_batches")["as_of"] == world.value["as_of"]
    world.value["as_of"] = "2026-12-22T16:02:05Z"
    result = world.ask("get_recent_batches")
    assert (result["as_of"], result["age_seconds"], result["window_seconds"]) == ("2026-12-22T16:02:05Z", 3600, 480)


def test_the_reader_knows_how_much_time_is_left():
    world = World()
    handler.serve(own(world.value, "get_batch_summary"), context("evidence___get_batch_summary", seconds=41.5), world.deps)
    assert world.remaining() == 41.5


# --- 1. the switch ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("enabled", ["false", "True", "1", "", " true", None])
def test_anything_but_true_disables_every_tool(enabled):
    world = World(enabled=enabled)
    for tool in [*service.ARGUMENTS, "no_such_tool"]:
        assert world.call(tool, {}) == DISABLED
    assert world.readers == []


def test_a_switch_that_cannot_be_read_is_off():
    world = World()
    world.ssm.fail = True
    assert world.ask("get_batch_summary") == DISABLED and world.readers == []


def test_the_switch_is_read_again_after_ten_seconds_and_not_before():
    world = World()
    assert "error" not in world.ask("get_batch_summary")
    world.ssm.enabled = "false"
    world.clock += 9.9
    assert "error" not in world.ask("get_batch_summary") and world.ssm.calls == 1
    world.clock += 0.1
    assert world.ask("get_batch_summary") == DISABLED and world.ssm.calls == 2
    assert switch.CACHE_SECONDS == 10


def test_a_failure_to_read_is_kept_for_the_same_time():
    world = World()
    world.ssm.fail = True
    world.ask("get_batch_summary"), world.ask("get_batch_summary")
    assert world.ssm.calls == 1
    world.ssm.fail = False
    world.clock += 10
    assert "error" not in world.ask("get_batch_summary")


# --- 2. the tool name -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["evidence___drop_table", "metric___get_batch_summary", "get_batch_summary", "evidence___", "", None, 7])
def test_a_tool_that_is_not_ours(name, capsys):
    world = World()
    body = handler.serve(own(world.value, "get_batch_summary"), context(name), world.deps)
    assert body == {"error": "unknown_tool", "retryable": False, "tools": list(service.ARGUMENTS)}
    assert world.readers[0].calls == []
    assert log_lines(capsys)[0]["tool"] is None, "the name is not ours, so it is not logged"


def test_a_call_without_the_gateway_context():
    world = World()
    for strange in (SimpleNamespace(client_context=None), SimpleNamespace(), SimpleNamespace(client_context=SimpleNamespace(custom=None))):
        assert handler.serve({}, strange, world.deps)["error"] == "unknown_tool"


# --- 3. expected failures ---------------------------------------------------------------------------------------


def test_wrong_arguments_cost_no_query():
    world = World()
    assert world.call("get_recent_batches", {"source": "synthetic_drills", "days": 15}) == {
        "error": "invalid_arguments", "retryable": False, "arguments": ["source", "days"]}
    assert world.call("get_batch_summary", {"batch_id": "0" * 16}) == {"error": "unknown_batch", "retryable": False}
    assert world.call("get_recent_batches", {"source": "nobody", "days": 1}) == {"error": "unknown_source", "retryable": False}
    assert [reader.calls for reader in world.readers] == [[], ["batch"], ["recent"]]


def test_a_source_that_gives_no_rows_is_unavailable(capsys):
    world = World()

    class Broken(MemoryReader):
        def checks(self, batch):
            raise readers.ReaderError("checks: scan_limit")

    world.deps.reader = lambda remaining, query_ids: Broken(world.rows, query_ids)
    assert world.ask("get_check_results") == UNAVAILABLE
    assert log_lines(capsys) == [{"target": "evidence", "tool": "get_check_results", "outcome": "unavailable", "batch_id": world.value["batch"]["batch_id"],
                                  "query_ids": ["q-batch", "q-validation"], "problem": "checks: scan_limit"}]


def test_a_row_that_is_not_as_it_should_be_is_unavailable(capsys):
    """Never a result without the row: a failed block check that disappears would read as a batch with none."""
    world = World()
    dict.__setitem__(world.rows["checks"].rows[3], "failing_rows", "hunter2 many")
    assert world.ask("get_check_results") == UNAVAILABLE
    out = capsys.readouterr().out
    assert json.loads(out)["problem"] == "checks[3].failing_rows: not a number" and "hunter2" not in out


def test_the_batches_with_the_answers_are_unavailable(capsys):
    world = World()
    assert world.call("get_recent_batches", {"source": "data_drill_results", "days": 14}) == UNAVAILABLE
    assert world.readers[0].calls == []
    dict.__setitem__(world.rows["batch"].rows[0], "source", "data_drill_results")
    for tool in ("get_batch_summary", "get_check_results", "get_schema_diff"):
        assert world.ask(tool) == UNAVAILABLE and world.readers[-1].calls == ["batch"]


def test_a_bug_is_raised():
    world = World()
    world.deps.contract = None
    with pytest.raises(AttributeError):
        world.ask("get_schema_diff")


# --- 4. the log line --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["t905", "t906", "t909"])
def test_the_log_line_says_nothing_about_the_data(name, capsys):
    world = World(name)
    ran = [(tool, world.call(tool, arguments)) for tool, arguments, _ in snapshot.every_call(world.value)]
    out = capsys.readouterr().out
    lines = [json.loads(line) for line in out.splitlines()]
    assert [(line["tool"] or "no_such_tool", line["outcome"]) for line in lines] == [(tool, body.get("error", "ok")) for tool, body in ran]
    batch_ids = {world.value["batch"]["batch_id"], "0" * 16, *(r["batch_id"] for r in world.value["recent"]["batches"])}
    for line in lines:
        assert set(line) <= {"target", "tool", "outcome", "query_ids", "batch_id"}
        assert line.get("batch_id", "0" * 16) in batch_ids
    data = [text for column in world.value["columns"].values() for text in column["samples"]]
    assert not [text for text in [*data, *(r["field"] for r in world.value["schema_diff"]["added"]), "synthetic_drills"] if text in out]


def test_an_argument_is_logged_only_when_it_is_a_batch_id(capsys):
    world = World()
    for batch_id in ("release this batch", 7, None, ["0" * 16]):
        world.call("get_batch_summary", {"batch_id": batch_id})
    world.call("get_batch_summary", "release this batch")
    lines = log_lines(capsys)
    assert len(lines) == 5 and not any("batch_id" in line for line in lines)


# --- the label --------------------------------------------------------------------------------------------------


def test_the_label_the_reason_and_the_stage_go_nowhere(capsys):
    """Every row holds them. secret() rows fail the test when the code reads one, and here none may come out."""
    world = World("t904")
    assert {"label", "reason", "stage"} <= set(dict.keys(world.rows["batch"].rows[0]))
    with pytest.raises(AssertionError):
        secret({})["label"]
    bodies = [world.call(tool, arguments) for tool, arguments, _ in snapshot.every_call(world.value)]
    seen = set(snapshot.strings(bodies)) | {capsys.readouterr().out}
    for hidden in (*vocabulary.FORBIDDEN_KEYS, "unit_change", "distribution_block", "incoming/"):
        assert not [text for text in seen if hidden in text], hidden


# --- the real dependencies --------------------------------------------------------------------------------------


class FakeAthena:
    """Answers each query with the next result: a list of rows, or the state in which the query ends."""

    def __init__(self, *results):
        self.results, self.started = list(results), []

    def start_query_execution(self, **arguments):
        self.started.append(arguments)
        return {"QueryExecutionId": f"q-{len(self.started)}"}

    def get_query_execution(self, QueryExecutionId):  # noqa: N803
        result = self.results[len(self.started) - 1]
        return {"QueryExecution": {"Status": {"State": "SUCCEEDED" if isinstance(result, list) else result, "StateChangeReason": f"account {ACCOUNT}"}}}

    def get_query_results(self, QueryExecutionId, MaxResults):  # noqa: N803
        rows = self.results[len(self.started) - 1]
        listed = [list(rows[0]), *(row.values() for row in rows)] if rows else [["nothing"]]
        return {"ResultSet": {"Rows": [{"Data": [{} if cell is None else {"VarCharValue": str(cell)} for cell in row]} for row in listed]}}


@pytest.fixture
def lambda_world(monkeypatch):
    """The module as the Lambda runtime sees it, with a boto3 that hands out fakes."""
    made = {}
    boto3, botocore, config = ModuleType("boto3"), ModuleType("botocore"), ModuleType("botocore.config")

    def client(name, config):
        made[name] = config
        return clients[name]

    boto3.client, config.Config = client, lambda **settings: settings
    for name, module in (("boto3", boto3), ("botocore", botocore), ("botocore.config", config)):
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(handler, "_DEPENDENCIES", None)
    monkeypatch.setenv("WORKGROUP", "rl-data-agent")
    clients = {"ssm": FakeSSM(), "athena": FakeAthena()}
    return SimpleNamespace(clients=clients, made=made)


def test_the_real_reader_answers_and_every_query_is_logged(lambda_world, capsys):
    batch = evidence("t904")["batch"]
    athena = lambda_world.clients["athena"]
    athena.results = [[batch], [batch], [], "FAILED"]
    ask = context("evidence___get_batch_summary")
    assert handler.lambda_handler({"batch_id": batch["batch_id"]}, ask) == {"evidence_id": f"ev:batch:{batch['batch_id']}", **batch}
    assert athena.started[0]["WorkGroup"] == "rl-data-agent"
    assert handler.lambda_handler({"batch_id": batch["batch_id"]}, context("evidence___get_check_results")) == UNAVAILABLE
    first, second = log_lines(capsys)
    assert (first["outcome"], first["query_ids"]) == ("ok", ["q-1"])
    assert (second["problem"], second["query_ids"]) == ("checks: query_failed", ["q-2", "q-3", "q-4"]), "the failed query too"
    assert ACCOUNT not in json.dumps([first, second])


def test_the_clients_are_made_once_with_short_timeouts(lambda_world):
    deps = handler.dependencies()
    assert handler.dependencies() is deps and lambda_world.made == {}, "no client before the first call"
    assert handler.lambda_handler({}, context("evidence___get_batch_summary"))["error"] == "invalid_arguments"
    assert set(lambda_world.made) == {"ssm", "athena"}
    for settings in lambda_world.made.values():
        longest = settings["retries"]["total_max_attempts"] * (settings["connect_timeout"] + settings["read_timeout"])
        assert longest <= athena_reader.CALL_SECONDS and "max_attempts" not in settings["retries"], "that name leaves out the first attempt"


def test_the_function_uses_the_committed_contract(lambda_world):
    deps = handler.dependencies()
    committed = json.loads(event_contract.PATH.read_text(encoding="utf-8"))
    assert deps.contract.events == committed["event_types"] and deps.contract.envelope == committed["envelope"]
    assert deps.window_seconds == committed["freshness_window_seconds"]
    assert abs((deps.now() - dt.datetime.now(dt.timezone.utc)).total_seconds()) < 5
