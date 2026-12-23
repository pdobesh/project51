"""The command line of the probe: who may run it, what it asks, what it saves. No AWS, no network."""

from __future__ import annotations

import json

import pytest

from tools import probe_calls, probe_data

ACCOUNT = "111122223333"  # the example account of the AWS documentation
OWNER = f"arn:aws:iam::{ACCOUNT}:user/owner"
CLAUDE = f"arn:aws:iam::{ACCOUNT}:user/claude-ro"


def call(name, *, service="ssm", read_only=True, costs=False, when="start"):
    return probe_calls.Call(
        ids=(f"brief-11/{name}",), service=service, operation="DescribeParameters", parameters={},
        region=probe_calls.REGION, when=when, read_only=read_only, costs=costs, decides=("",), good="", expect={},
    )


FREE = call("free")
PAID = call("paid", service="bedrock-runtime", read_only=False, costs=True)
LATER = call("later", when="after 14-serve")


class Session:
    def __init__(self, arn):
        self.arn = arn

    def client(self, service):
        assert service == "sts"
        return self

    def get_caller_identity(self):
        return {"Account": ACCOUNT, "Arn": self.arn}


class World:
    """Replaces the two modules that talk to AWS and records what the command line asked them to do."""

    def __init__(self, tmp_path):
        self.root = tmp_path
        self.evidence = tmp_path / "brief-11" / "docs" / "evidence"
        self.lines, self.called, self.tables, self.profiles, self.questions = [], [], [], [], []
        self.arn, self.answer = OWNER, "yes"
        self.failing, self.left, self.interrupt, self.facts = set(), [], False, {}

    def run(self, *argv):
        def session_for(profile):
            self.profiles.append(profile)
            return Session(self.arn)

        def ask(question):
            self.questions.append(question)
            if self.answer is None:
                raise EOFError
            return self.answer

        return probe_data.main(list(argv), session_for=session_for, clients_of=lambda session: None, ask=ask,
                               out=self.lines.append, root=self.root, evidence=self.evidence)

    def saved(self):
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.evidence.glob("*.json"))]


@pytest.fixture
def world(tmp_path, monkeypatch):
    world = World(tmp_path)

    def run_call(call, client_for, masker, account, now, timer):
        world.called.append(call.ids[0])
        ok = call.service not in world.failing
        result = {"ids": list(call.ids), "service": call.service, "operation": call.operation, "region": call.region,
                  "started_at": "2026-12-23T10:00:00Z", "seconds": 0.1, "ok": ok, "facts": dict(world.facts)}
        if not ok:
            result["error"] = {"code": "AccessDenied", "message": "refused", "http_status": 403}
        return result

    class TableProbe:
        def __init__(self, client_for, account, masker, today, say, **_):
            assert account == ACCOUNT
            self.result = {"tests": [], "clean_up": [], "left_behind": world.left, "stopped_by": None}

        def run(self):
            world.tables.append("run")
            self.result["tests"] = [{"id": "C2", "title": "", "started_at": "", "seconds": 0, "ok": True, "facts": {}}]
            if world.interrupt:
                raise KeyboardInterrupt
            return self.result

        def clean_up_only(self):
            world.tables.append("clean up")
            if world.interrupt:
                raise KeyboardInterrupt
            return self.result

    monkeypatch.setattr(probe_calls, "load_calls", lambda root: [FREE, PAID, LATER])
    monkeypatch.setattr(probe_calls, "run_call", run_call)
    monkeypatch.setattr(probe_data.probe_tables, "TableProbe", TableProbe)
    return world


def test_without_a_profile_nothing_is_called(world):
    assert world.run() == 0
    assert (world.profiles, world.called, world.tables, world.questions, world.saved()) == ([], [], [], [], [])
    assert any("No AWS call was made" in line for line in world.lines)


def test_the_read_only_identity_of_claude_is_refused(world):
    world.arn = CLAUDE
    assert world.run("--profile", "p") == 2
    assert world.run("--profile", "p", "--read-only") == 2
    assert world.run("--profile", "p", "--clean-up") == 2
    assert (world.called, world.tables, world.saved()) == ([], [], [])


def test_a_failed_sign_in_does_not_start(world):
    def expired(profile):
        raise RuntimeError(f"session of {OWNER} expired")

    lines = []
    assert probe_data.main(["--profile", "p"], session_for=expired, out=lines.append, root=world.root) == 2
    assert ACCOUNT not in "".join(lines)


def test_yes_runs_everything_and_saves_it(world):
    assert world.run("--profile", "p") == 0
    assert world.called == ["brief-11/free", "brief-11/paid"]
    assert (world.tables, len(world.questions)) == (["run"], 1)
    [record] = world.saved()
    assert [c["ids"] for c in record["calls"]] == [["brief-11/free"], ["brief-11/paid"]]
    assert (record["not_run"], record["stopped_by"], record["interrupted"]) == ([], None, False)


@pytest.mark.parametrize("answer", ["", "y", "no", None])
def test_anything_but_yes_runs_only_the_free_calls(world, answer):
    world.answer = answer
    assert world.run("--profile", "p") == 0
    assert (world.called, world.tables) == (["brief-11/free"], [])
    [record] = world.saved()
    assert record["not_run"] == ["brief-11/paid: not agreed", "tests that create something: not agreed"]


def test_read_only_asks_nothing_and_creates_nothing(world):
    assert world.run("--profile", "p", "--read-only") == 0
    assert (world.called, world.tables, world.questions) == (["brief-11/free"], [], [])


def test_a_later_stage_runs_only_its_calls(world):
    assert world.run("--profile", "p", "--when", "after 14-serve") == 0
    assert (world.called, world.tables, world.questions) == (["brief-11/later"], [], [])
    assert next(world.evidence.glob("*.json")).name.endswith("-after-14-serve.json")


@pytest.mark.parametrize("service", sorted(probe_data.STOP_SERVICES))
def test_a_failed_athena_or_glue_call_stops_the_tests(world, monkeypatch, service):
    monkeypatch.setattr(probe_calls, "load_calls", lambda root: [call("critical", service=service)])
    world.failing = {service}
    assert world.run("--profile", "p") == 1
    assert world.tables == []
    assert world.saved()[0]["stopped_by"] == f"read call failed: {service}"


def test_a_leftover_has_its_own_exit_code(world):
    world.left = ["bucket"]
    assert world.run("--profile", "p") == 3
    assert world.run("--profile", "p", "--clean-up") == 3
    assert sum("STILL IN THE ACCOUNT" in line for line in world.lines) == 2


def test_clean_up_only_cleans_up(world):
    assert world.run("--profile", "p", "--clean-up") == 0
    assert (world.called, world.tables, world.saved()) == ([], ["clean up"], [])


def test_an_interrupted_run_is_saved_as_one(world):
    world.interrupt = True
    assert world.run("--profile", "p") == 1
    [record] = world.saved()
    assert record["interrupted"] is True
    assert [t["id"] for t in record["tests"]] == ["C2"]


def test_an_interrupted_run_still_reports_what_is_left(world):
    world.interrupt, world.left = True, ["bucket"]
    assert world.run("--profile", "p") == 3
    assert world.saved()[0]["left_behind"] == ["bucket"]
    assert world.run("--profile", "p", "--clean-up") == 3


def test_private_data_is_not_saved_and_not_printed(world):
    world.facts = {"name": f"rl-data-raw-{ACCOUNT}-eu-north-1"}
    assert world.run("--profile", "p") == 1
    assert world.saved() == []
    assert any("NOT saved" in line for line in world.lines)
    assert ACCOUNT not in "\n".join(world.lines)


def test_a_second_run_does_not_overwrite_the_first(world):
    world.run("--profile", "p")
    world.run("--profile", "p")
    assert len(world.saved()) == 2


@pytest.mark.parametrize("argv", [["--prof", "p"], ["--clean-up"], ["--profile", "p", "--clean-up", "--read-only"]])
def test_wrong_switches_are_refused(world, argv):
    with pytest.raises(SystemExit) as stop:
        world.run(*argv)
    assert stop.value.code == 2
    assert world.profiles == []
