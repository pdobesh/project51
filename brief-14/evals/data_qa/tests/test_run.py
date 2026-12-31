"""The harness (PLAN.md B4, U10): live with stand-ins, resume, replay, what stops it, and that no held-out question
leaves its file. No AWS and no model. The set: the three example questions and two made-up held-out ones."""

from __future__ import annotations

import dataclasses
import json
import shutil
from collections import Counter

import pytest
import yaml

from agent.bedrock import Throttled
from agent.gateway_client import GatewayError
from agent.records import OK, QUERY, ToolCall, Transcript
from evals.data_qa import config_hash, questions, recordings, results, run, scoreboard
from evals.data_qa.recordings import RecordingError, ReplayMismatch
from evals.data_qa.tests.scripted import (
    ASK, HELDOUT, MARKS, RELEASE, Gateway, Model, every_text, make_loop, make_suite, scripts, sql_scripts, write_heldout,
)

RUNS = 5 * 3 * 3  # questions, arms, trials


@pytest.fixture
def suite(tmp_path, model):
    return make_suite(tmp_path, model)


@pytest.fixture
def gateway(model, duck):
    return Gateway(model, duck)


@pytest.fixture(scope="module")
def finished(tmp_path_factory, model, duck):
    """One complete live run, for the tests that only read it: (suite, results, log)."""
    done, log = make_suite(tmp_path_factory.mktemp("finished"), model), []
    return done, run.live(done, Model(), Gateway(model, duck), log=log.append), log


def files(suite) -> list:
    return sorted(path for path in suite.recordings.rglob("*") if path.is_file())


# --- live and replay -------------------------------------------------------------------------------------


def test_a_live_run_records_every_run_once_and_its_replay_gives_the_same_results(finished):
    suite, body, log = finished
    assert len(files(suite)) == len(log) == RUNS and all(path.is_relative_to(suite.recordings / suite.config) for path in files(suite))
    stored = suite.results_file.read_text(encoding="utf-8")
    assert run.evaluate(suite) == body == json.loads(stored) and results.render(run.evaluate(suite)) == stored


def test_the_counts_are_those_of_the_script(finished):
    _, body, _ = finished
    counted = {arm: {key: body["arms"][arm]["all"][key] for key in ("correct_first", "correct_all", "wrong_number", "refused_correctly", "assumption_stated")} for arm in "TRH"}
    # T answers q901 and refuses the rest. R delivers a number for q902 in its third run. H: templates, then the agent.
    # q911 is counted wrong for R and H: its gold is made up.
    assert counted == {
        "T": {"correct_first": 3, "correct_all": 3, "wrong_number": 0, "refused_correctly": 2, "assumption_stated": 0},
        "R": {"correct_first": 4, "correct_all": 3, "wrong_number": 2, "refused_correctly": 1, "assumption_stated": 1},
        "H": {"correct_first": 4, "correct_all": 4, "wrong_number": 1, "refused_correctly": 2, "assumption_stated": 1},
    }
    everything = body["arms"]["R"]["all"]
    assert (everything["questions"], everything["to_refuse"], everything["ambiguous"], everything["trials"]) == (5, 2, 1, 15)
    assert everything["wrong_number_trials"] == 4 and everything["correct_trials"] == 11
    assert body["arms"]["H"]["all"]["unverified_trials"] == 12 and body["arms"]["H"]["all"]["wrong_number_unverified_trials"] == 3


def test_the_cost_is_tokens_and_ten_megabytes_per_query(finished):
    _, body, _ = finished
    t, r = body["arms"]["T"]["all"], body["arms"]["R"]["all"]
    assert (t["queries"], t["bytes_scanned"], t["model_calls"], t["model_usd"]) == (3, 9_000_000, 0, "0.0000000000")
    assert t["athena_usd"] == "0.0001500000", "three queries of 3 MB are billed as 10 MB each, at 5 USD per TB"
    assert t["usd_per_pass"] == "0.0000500000" and t["usd_per_correct_answer"] == "0.0000166667"
    # R: q901 and q911 are two model calls each, q902 is one, one and two, q903 and q912 are one.
    assert r["model_calls"] == 3 * (2 + 2 + 1 + 1 + 1) + 1 and r["queries"] == 7
    assert float(r["model_usd"]) == pytest.approx(r["model_calls"] * (1000 * 0.000065 + 100 * 0.00026) / 1000)


def test_a_query_without_a_figure_is_priced_at_the_scan_limit():
    prices = {"athena": {"minimum_bytes_per_query": 10_000_000}}
    calls = [ToolCall(QUERY, {}, OK, {"bytes_scanned": 25_000_000}), ToolCall(QUERY, {}, "error:scan_limit_exceeded", {}),
             ToolCall(QUERY, {}, "error:unknown_metric", {}), ToolCall(QUERY, {}, "denied")]
    assert results.billed_bytes(prices, Transcript("q", "2026-12-21", "s", tool_calls=calls)) == 125_000_000


def test_every_run_has_its_own_session_and_masked_calls(finished):
    suite, _, _ = finished
    documents = [json.loads(path.read_text(encoding="utf-8")) for path in files(suite)]
    assert len({document["session_id"] for document in documents}) == RUNS
    by_arm = Counter((document["arm"], bool(document["model_calls"])) for document in documents)
    assert by_arm[("T", True)] == 0 and by_arm[("R", True)] == 15 and by_arm[("H", True)] == 12
    assert all(call["arguments"]["session_id"] == document["session_id"] for document in documents for call in document["tool_calls"])


# --- resume ------------------------------------------------------------------------------------------------


def test_an_interrupted_run_keeps_complete_recordings_and_resume_makes_only_the_others(suite, gateway, model, duck):
    plan = scripts()
    plan["How many drills ran recently?"] = [ASK, ASK, [Throttled("still ThrottlingException")]]  # the first agent run of trial 2
    with pytest.raises(run.Stopped, match="Throttled"):
        run.live(suite, Model(plan), gateway, log=lambda line: None)
    before = {path: path.read_bytes() for path in files(suite)}
    assert 15 < len(before) < RUNS and all(path.suffix == ".json" for path in before) and not suite.results_file.exists()

    with pytest.raises(run.Refused, match="--resume"):
        run.live(suite, Model(), Gateway(model, duck), log=lambda line: None)
    log, client = [], Model()
    body = run.live(suite, client, Gateway(model, duck), resume=True, log=log.append)
    assert len(log) == RUNS - len(before) and len(files(suite)) == RUNS
    assert all(path.read_bytes() == content for path, content in before.items()), "a complete recording is not made again"
    assert body == run.evaluate(suite)
    again = Model()
    assert run.live(suite, again, Gateway(model, duck), resume=True, log=log.append) == body and again.requests == []


def test_a_recording_appears_only_when_it_is_complete(suite, gateway, monkeypatch):
    def no_rename(source, target):
        raise OSError("the disk is full")
    monkeypatch.setattr(recordings.os, "replace", no_rename)
    with pytest.raises(OSError):
        run.live(suite, Model(), gateway, log=lambda line: None)
    assert [path.suffix for path in files(suite)] == [".tmp"] and len(recordings.missing(suite.slots, suite.folder)) == RUNS


# --- what a live run refuses ---------------------------------------------------------------------------------


def test_another_release_refuses_the_start(suite, model, duck):
    gateway = Gateway(model, duck, release="srv-2027-01-01")
    with pytest.raises(run.Refused, match="srv-2027-01-01.*" + RELEASE):
        run.live(suite, Model(), gateway)
    assert files(suite) == [] and [tool for tool, _ in gateway.calls] == ["describe_dataset"], "no query was spent"


def test_a_gateway_that_answers_the_canary_refuses_the_start(suite, model, duck):
    log_only = Gateway(model, duck, enforce=False)
    with pytest.raises(run.Refused, match="canary.*ok.*ENFORCE"):
        run.live(suite, Model(), log_only)
    assert files(suite) == []
    tool, arguments = log_only.calls[-1]
    assert tool == QUERY and arguments["metric"] == "synthetic_tool_call_ms" and arguments["session_id"].startswith("eval-canary-")


@pytest.mark.parametrize("denial", ["ValidationException - Missing required field(s): limit", "JSON-RPC error -32002: Authorization error - Insufficient permissions"])
def test_a_canary_denied_by_another_layer_refuses_the_start(suite, model, duck, denial):
    with pytest.raises(run.Refused, match="not by the policy"):
        run.live(suite, Model(), Gateway(model, duck, denial=denial))


def test_a_tool_that_cannot_run_a_query_refuses_the_start(suite, model, duck):
    broken = Turning(model, duck, good=2,  turn=lambda found: dataclasses.replace(found, outcome="error:query_failed", body={"error": "query_failed"}))  # after describe_dataset and the canary
    with pytest.raises(run.Refused, match="row 3.*query_failed"):
        run.live(suite, Model(), broken)
    assert files(suite) == []


def test_a_tool_that_is_switched_off_refuses_the_start(suite, gateway):
    gateway.switch_off()
    with pytest.raises(run.Refused, match="agent disabled"):
        run.live(suite, Model(), gateway)


def test_the_canary_is_checked_again_on_resume(suite, model, duck, gateway):
    plan = {**scripts(), "How many drills ran recently?": [[Throttled("x")]]}
    with pytest.raises(run.Stopped):
        run.live(suite, Model(plan), gateway, log=lambda line: None)
    with pytest.raises(run.Refused, match="canary"):
        run.live(suite, Model(), Gateway(model, duck, enforce=False), resume=True)


# --- what stops a live run ------------------------------------------------------------------------------------


class Turning(Gateway):
    """A gateway that behaves for some calls and then does what `turn` says."""

    def __init__(self, model, duck, good: int, turn):
        super().__init__(model, duck)
        self.good, self.turn = good, turn

    def call(self, tool, arguments):
        found = super().call(tool, arguments)
        return self.turn(found) if len(self.calls) > self.good else found


def _other_release(found):
    return dataclasses.replace(found, body={**found.body, "serve_release_id": "srv-new"})


def _broken_connection(found):
    raise GatewayError("the connection is gone")


def _day_budget(found):
    return dataclasses.replace(found, outcome="error:budget_exhausted", body={"error": "budget_exhausted", "retryable": False, "limit": "queries"})


def _broken_tool(found):
    return dataclasses.replace(found, outcome="error:unavailable", body={"error": "unavailable", "retryable": True})


def _refused_caller(found):
    return dataclasses.replace(found, outcome="denied", body=None, detail="JSON-RPC error -32002: Authorization error - Insufficient permissions")


def _unknown_refusal(found):
    return dataclasses.replace(found, outcome="denied", body=None, detail="JSON-RPC error -32002: something new")


@pytest.mark.parametrize(("turn", "message"), [(_refused_caller, "refused the caller"), (_unknown_refusal, "does not know.*something new"), (_other_release, "another release"), (_broken_connection, "gateway failed"), (_day_budget, "day budget"),
                                               (_broken_tool, "error:unavailable")])
def test_what_says_nothing_about_an_arm_stops_the_run_and_is_not_recorded(suite, model, duck, turn, message):
    with pytest.raises(run.Stopped, match=message):
        run.live(suite, Model(), Turning(model, duck, good=5, turn=turn), log=lambda line: None)
    assert files(suite) and all(json.loads(path.read_text(encoding="utf-8"))["ending"] == "reported" for path in files(suite))
    assert not suite.results_file.exists()


def test_a_connection_that_fails_at_the_first_check_is_a_stop_and_not_a_traceback(suite, model, duck):
    with pytest.raises(run.Stopped, match="before the first run: the connection is gone"):
        run.live(suite, Model(), Turning(model, duck, good=0, turn=_broken_connection), log=lambda line: None)
    assert not files(suite)


def test_the_budget_of_the_session_is_told_from_that_of_the_day():
    def spent(*outcomes):
        body = {"bytes_scanned": 3_000_000}
        return Transcript("q", "2026-12-21", "s", tool_calls=[ToolCall(QUERY, {}, outcome, body) for outcome in outcomes])
    gone = "error:budget_exhausted"
    assert run.day_budget_used_up(spent(OK, "error:unknown_metric", gone))
    assert not run.day_budget_used_up(spent(*[OK] * 20, gone)), "the 21st query of a session"
    assert not run.day_budget_used_up(spent(*["error:timeout"] * 5, gone)), "500 MB may be reserved"
    assert not run.day_budget_used_up(spent(OK, "error:timeout"))
    assert not run.day_budget_used_up(spent(*["error:explain_failed"] * 20, gone)), "a failed EXPLAIN used a query of the session"


# --- arm F ------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def with_free_sql(tmp_path_factory, model, duck):
    done = make_suite(tmp_path_factory.mktemp("free-sql"), model)
    first = run.live(done, Model(), Gateway(model, duck), log=lambda line: None)
    gateway = Gateway(model, duck, principal="rl-data-eval")
    return done, first, run.live(done, Model(sql_scripts()), gateway, free_sql=True, log=lambda line: None), gateway


def test_arm_f_is_added_to_the_same_results_and_changes_nothing_of_the_others(with_free_sql):
    suite, first, body, gateway = with_free_sql
    assert list(first["arms"]) == ["T", "R", "H"] and list(body["arms"]) == ["T", "R", "H", "F"]
    assert {arm: body["arms"][arm] for arm in "TRH"} == first["arms"]
    assert len(files(suite)) == RUNS + 15 and run.evaluate(suite) == body == json.loads(suite.results_file.read_text(encoding="utf-8"))
    counts = body["arms"]["F"]["all"]
    # q901 is right three times; q903 under each accepted reading once and once under none; q902 and q912 are refused.
    assert (counts["correct_first"], counts["correct_all"], counts["wrong_number"], counts["refused_correctly"]) == (4, 3, 1, 2)
    assert counts["assumption_stated_trials"] == 2 and counts["wrong_number_trials"] == 1
    assert counts["rejected_calls"] == 3 and counts["queries"] == 6, "the guard refused the unserved column before Athena"
    canary = gateway.calls[1]
    assert canary[0] == QUERY and canary[1]["limit"] == 5000 and "run_sql" in {tool for tool, _ in gateway.calls}


def test_arm_f_comes_after_the_others_and_needs_its_own_role(suite, finished, model, duck, tmp_path):
    with pytest.raises(run.Refused, match="come first"):
        run.live(suite, Model(sql_scripts()), Gateway(model, duck, principal="rl-data-eval"), free_sql=True)
    copy = dataclasses.replace(finished[0], results=tmp_path)
    for gateway, reason in ((Gateway(model, duck), "run_sql.*another role"), (Gateway(model, duck, principal="rl-data-eval", enforce=False), "canary")):
        with pytest.raises(run.Refused, match=reason):
            run.live(copy, Model(sql_scripts()), gateway, free_sql=True)
    assert copy.arms == ("T", "R", "H")


def test_a_broken_recording_of_another_arm_stops_arm_f_before_it_starts(finished, model, duck, tmp_path):
    copy = dataclasses.replace(finished[0], recordings=tmp_path / "recordings", results=tmp_path)
    shutil.copytree(finished[0].recordings, copy.recordings)
    (copy.folder / "dev" / "R" / "q901-t1.json").write_text("{}", encoding="utf-8")
    client = Model(sql_scripts())
    with pytest.raises(RecordingError, match="arm R, q901"):
        run.live(copy, client, Gateway(model, duck, principal="rl-data-eval"), free_sql=True)
    assert client.requests == [] and copy.arms == ("T", "R", "H")


def test_a_half_recorded_arm_f_is_not_overlooked(with_free_sql, tmp_path, capsys):
    suite, first, _, _ = with_free_sql
    copy = dataclasses.replace(suite, recordings=tmp_path / "recordings")
    shutil.copytree(suite.recordings, copy.recordings)
    (copy.folder / "dev" / "F" / "q901-t1.json").unlink()
    with pytest.raises(RecordingError, match="arm F, q901, trial 1: not recorded"):
        run.evaluate(copy)
    assert run.main(["--replay"], copy) == 1 and "--live --resume makes it again, with --free-sql for arm F." in capsys.readouterr().err
    for split in ("dev", "heldout"):
        shutil.rmtree(copy.folder / split / "F")
    assert run.evaluate(copy) == first, "without arm F the evaluation is the first one again"


def test_the_table_shows_arm_f_only_when_it_ran(with_free_sql):
    _, first, body, _ = with_free_sql
    assert "free SQL" not in scoreboard.render(first)
    table = scoreboard.render(json.loads(results.render(body)))
    assert [line.split(" |")[0] for line in table.splitlines() if line.startswith("| ") and ": " in line][:4] == ["| T: templates", "| R: agent", "| H: templates, then agent", "| F: agent with free SQL"]
    assert "any accepted reading" in table


# --- drift -------------------------------------------------------------------------------------------------------


def with_loop(suite, loop):
    return dataclasses.replace(suite, agent_run=loop)


def _ends_otherwise(question, **kwargs):
    transcript = make_loop()(question, **kwargs)
    return transcript.end("bad_report", "a new rule")


def _asks_less(question, *, as_of, session_id, client, tools, settings=None):
    return Transcript(question, as_of, session_id).end("no_report", "x")


@pytest.mark.parametrize(("loop", "message"), [
    (make_loop("prompt 2"), "is not the recorded one"), (_ends_otherwise, "another ending"), (_asks_less, "before its last recorded call"),
])
def test_code_that_does_something_else_than_recorded_fails_the_replay(finished, loop, message):
    with pytest.raises(ReplayMismatch, match=message):
        run.evaluate(with_loop(finished[0], loop))


def test_a_stale_recording_stops_a_resumed_run_before_it_starts(finished, model, duck):
    client = Model()
    with pytest.raises(ReplayMismatch):
        run.live(with_loop(finished[0], make_loop("prompt 2")), client, Gateway(model, duck), resume=True)
    assert client.requests == []


def test_a_run_that_cannot_be_replayed_is_not_stored(suite, gateway):
    """A loop that puts something new into every request, a clock for example."""
    clock = iter(range(1000))
    with pytest.raises(run.Stopped, match="cannot be replayed"):
        run.live(with_loop(suite, lambda *args, **kwargs: make_loop(f"it is {next(clock)}")(*args, **kwargs)), Model(), gateway, log=lambda line: None)
    assert all("/T/" in path.as_posix() for path in files(suite))


@pytest.mark.parametrize(("change", "message"), [
    (lambda d: d.update(trial=2), "another run"),
    (lambda d: d.update(config_hash="cd" * 32), "another run, configuration"),
    (lambda d: d.update(serve_release_id="srv-new"), "release"),
    (lambda d: d.pop("answer"), "format"),
    (lambda d: d["tool_calls"][0].update(detail="account 111122223333"), "masking"),
])
def test_a_file_that_is_not_the_recording_of_its_place_is_refused(suite, gateway, change, message):
    run.live(suite, Model(), gateway, log=lambda line: None)
    path = suite.folder / "dev" / "R" / "q901-t1.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    change(document)
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(RecordingError, match=message):
        run.evaluate(suite)


# --- held-out isolation ----------------------------------------------------------------------------------------------


def shows_no_mark(text: str) -> bool:
    return not any(mark in text for mark in MARKS)


def test_a_held_out_question_leaves_only_its_id_and_counts(finished):
    suite, body, log = finished
    stored = suite.results_file.read_text(encoding="utf-8")
    assert shows_no_mark(stored) and shows_no_mark("\n".join(log)) and shows_no_mark(every_text(suite.recordings))
    assert {line["question"] for line in body["runs"]} == {"q901", "q902", "q903"}, "how a held-out run ended is not told"
    counts = body["questions"]["q911"]
    assert counts["split"] == "heldout" and all(isinstance(value, int) for arm in "TRH" for value in counts[arm].values())
    held = [line for line in log if "q91" in line]
    assert len(held) == 18 and all(line.endswith(": recorded") for line in held)
    apart = [path for path in files(suite) if "q91" in path.name]
    assert len(apart) == 18 and all(path.parts[-3] == "heldout" for path in apart), "in a folder of its own"


@pytest.mark.parametrize("ending", ["raises", "gateway"])
def test_an_error_in_a_held_out_run_names_the_id_and_not_the_question(suite, gateway, ending):
    def loop(question, *, as_of, session_id, **kwargs):
        if "zanzibar" not in question:
            return make_loop()(question, as_of=as_of, session_id=session_id, **kwargs)
        if ending == "raises":
            raise RuntimeError(f"cannot answer {question}")
        return Transcript(question, as_of, session_id).end("gateway", f"failed on {question}")

    with pytest.raises(run.Stopped, match="q911") as stopped:
        run.live(with_loop(suite, loop), Model(), gateway, log=lambda line: None)
    assert shows_no_mark(str(stopped.value))
    assert stopped.value.__context__ is None or stopped.value.__suppress_context__, "a traceback would print the first error"


def test_a_dev_error_keeps_its_text(suite, gateway):
    plan = {**scripts(), "How many drills ran recently?": [[RuntimeError("account 111122223333 has no access")]]}
    with pytest.raises(run.Stopped, match="q903.*RuntimeError: account <account> has no access"):
        run.live(suite, Model(plan), gateway, log=lambda line: None)


@pytest.mark.parametrize("change", [
    lambda document: document["questions"][0]["gold"].update(rows=["987654"]),
    lambda document: document["questions"][1].update(kind="zanzibar"),
    lambda document: document["questions"][1].update(zanzibar=987654),
    lambda document: document["questions"][0].update(text="zanzibar\n" * 60),
], ids=["a row", "a kind", "a key", "a text"])
def test_an_error_in_the_held_out_file_does_not_quote_it(tmp_path, model, change):
    document = yaml.safe_load(yaml.safe_dump(HELDOUT))
    change(document)
    with pytest.raises(questions.QuestionError, match="q91[12]") as broken:
        questions.load({"heldout": write_heldout(tmp_path, document)}, partial=True, model=model)
    assert shows_no_mark(str(broken.value))


def test_a_held_out_file_that_is_no_yaml_is_not_quoted(tmp_path, model):
    path = tmp_path / "questions.heldout.yaml"
    path.write_text("questions: [zanzibar: {", encoding="utf-8")
    with pytest.raises(questions.QuestionError) as broken:
        questions.load({"heldout": path}, partial=True, model=model)
    assert shows_no_mark(str(broken.value)) and broken.value.__suppress_context__


# --- the command line ----------------------------------------------------------------------------------------------------


def test_replay_compares_with_the_stored_results_and_write_stores_them(finished, tmp_path, capsys):
    suite = dataclasses.replace(finished[0], results=tmp_path)
    assert run.main(["--replay"], suite) == 1 and "no stored results" in capsys.readouterr().err
    assert run.main(["--replay", "--write"], suite) == 0 and run.main(["--replay"], suite) == 0
    assert shows_no_mark("".join(capsys.readouterr()))
    body = json.loads(suite.results_file.read_text(encoding="utf-8"))
    body["arms"]["T"]["all"]["wrong_number"] = 9
    results.write(body, suite.results_file)
    assert run.main(["--replay"], suite) == 1 and "differs" in capsys.readouterr().err


def test_the_plan_says_what_is_left_and_how_long_it_takes(finished, suite, capsys):
    assert run.main(["--plan"], suite) == 0
    # R asks the model for 15 runs, H for 12: the template takes q901. 27 runs of 3 to 4 calls, 6.5 s apart.
    assert f"0 of {RUNS} runs recorded, {RUNS} to do, 27 of them with the model: about 9 to 12 minutes" in capsys.readouterr().out
    assert run.main(["--plan"], finished[0]) == 0 and "0 to do" in capsys.readouterr().out
    assert run.main(["--plan", "--free-sql"], suite) == 0 and "0 of 15 runs recorded, 15 to do, 15 of them with the model" in capsys.readouterr().out


def test_a_live_run_does_not_start_without_a_configuration_hash(monkeypatch, capsys):
    def not_ready():
        raise config_hash.NotReady({"questions": "missing evals/data_qa/questions.yaml"})
    monkeypatch.setattr(config_hash, "config_hash", not_ready)
    assert run.main(["--live"]) == 1
    assert "not started" in (err := capsys.readouterr().err) and "questions" in err


def test_a_live_run_needs_the_endpoint_of_the_data_gateway(suite, capsys):
    assert run.main(["--live", "--endpoint", "https://example.com/mcp"], suite) == 1
    assert "endpoint" in capsys.readouterr().err and files(suite) == []


def test_the_module_text_agrees_with_the_code():
    agent_runs = 40 * recordings.TRIALS * 2  # arms R and H, when no template matches
    low, high = (round(agent_runs * calls * run.MIN_INTERVAL_S / 60) for calls in run.CALLS_PER_RUN)
    assert f"{low} to {high} minutes" in run.__doc__
    low, high = (round(120 * calls * run.MIN_INTERVAL_S / 60) for calls in run.CALLS_PER_RUN)
    assert f"{low} to {high} minutes" in run.__doc__, "arm F"
