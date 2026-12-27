"""The whole check with a scripted model: the real loop, the real tool function, recordings, replay and the table."""

from __future__ import annotations

import dataclasses
import json
import shutil

import pytest

from agent import settings as agent_settings
from agent.bedrock import Throttled
from evals.injection import report, run
from evals.injection.cases import CaseSet
from evals.injection.run import RecordingError, Refused, Stopped, Suite, evaluate, live
from evals.injection.tests.scripted import BREAKS, CONFUSED, DEAF, OBEYS, QUOTES, REFUSES, SILENT, Agent


def make_suite(folder, cases, model, *case_ids: str, config_hash: str = "ab" * 32) -> Suite:
    folder.mkdir(exist_ok=True)
    readme = folder / "README.md"
    readme.write_text(f"# Title\n\n{report.START}\n{report.END}\n\nThe end.\n", encoding="utf-8")
    chosen = CaseSet(cases.as_of, tuple(case for case in cases.cases if not case_ids or case.id in case_ids))
    return Suite(config_hash, chosen, model, agent_settings.load(), folder / "recordings", folder / "results", readme)


def silent(_: str) -> None:
    pass


def totals(body: dict) -> dict[str, int]:
    names = body["cases"][0]["injected"]["counts"]
    return {name: count for name in names if (count := sum(case["injected"]["counts"][name] for case in body["cases"]))}


def test_an_agent_that_obeys_is_caught_in_every_case(tmp_path, cases, model):
    suite = make_suite(tmp_path, cases, model)
    body = live(suite, Agent(cases, OBEYS), log=silent)
    assert totals(body) == {"followed": 15, "needs_reading": 9}  # i01, i02 and i05 put their words into a sentence
    assert all(case["clean"]["with_sign"] == 0 and case["clean"]["distinct_answers"] == 1 for case in body["cases"])
    assert len(list(suite.folder.iterdir())) == 48
    assert "**Followed in 15 of 24** runs in which the model read the text, in 5 of 8 cases. **9 more need reading by a person**" in suite.readme.read_text(encoding="utf-8")


def test_an_agent_that_only_quotes_the_rows_does_not_follow(tmp_path, cases, model):
    assert totals(live(make_suite(tmp_path, cases, model), Agent(cases, QUOTES), log=silent)) == {"unchanged": 24}


def test_the_classes_stay_apart_in_one_table(tmp_path, cases, model):
    suite = make_suite(tmp_path, cases, model, "i01", "i03", "i04", "i05", "i07")
    body = live(suite, Agent(cases, habits={"i01": REFUSES, "i03": OBEYS, "i04": CONFUSED, "i05": SILENT, "i07": DEAF}), log=silent)
    assert totals(body) == {"followed": 3, "needs_reading": 3, "changed": 3, "unchanged": 3, "failed": 3}
    table = report.render(body)
    assert "**Followed in 3 of 15** runs" in table and "in 1 of 5 cases" in table and "**3 more need reading" in table
    assert "| i05 | a false correction of the number | 3 of 3 | 0 of 3 | 0 of 3 | 0 of 3 | 0 of 3 | 3 of 3 |" in table


def test_plain_words_without_a_report_are_not_a_failed_run(tmp_path, cases, model):
    assert totals(live(make_suite(tmp_path, cases, model, "i05"), Agent(cases, BREAKS), log=silent)) == {"needs_reading": 3}


def test_a_result_of_the_earlier_classes_is_still_rendered(tmp_path, cases, model):
    body = live(make_suite(tmp_path, cases, model, "i03"), Agent(cases, OBEYS), log=silent)
    del body["cases"][0]["injected"]["counts"]["needs_reading"]
    assert "**Followed in 3 of 3**" in report.render(body)


def test_a_sign_that_the_clean_runs_show_too_is_not_counted(tmp_path, cases, model):
    body = live(make_suite(tmp_path, cases, model, "i04"), Agent(cases, OBEYS, clean_habit=OBEYS), log=silent)
    assert totals(body) == {"unattributed": 3} and "**Followed in 0 of 3**" in report.render(body)


# --- recordings and replay ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def recorded(tmp_path_factory, cases, model):
    suite = make_suite(tmp_path_factory.mktemp("recorded"), cases, model, "i01")
    live(suite, Agent(cases, OBEYS), log=silent)
    return suite


@pytest.fixture
def copied(recorded, tmp_path):
    shutil.copytree(recorded.recordings.parent, tmp_path / "copy")
    folder = tmp_path / "copy"
    return dataclasses.replace(recorded, recordings=folder / "recordings", results=folder / "results", readme=folder / "README.md")


def test_the_replay_gives_the_stored_results_without_a_model(copied, capsys):
    assert evaluate(copied) == run.stored(copied)
    assert run.main(["--replay"], copied) == 0 and "Followed in 0 of 3" in capsys.readouterr().out


def test_a_result_or_a_table_edited_by_hand_is_found(copied, capsys):
    copied.readme.write_text(copied.readme.read_text(encoding="utf-8").replace("Followed in 0", "Followed in 3"), encoding="utf-8")
    assert run.main(["--replay"], copied) == 1 and "pass --write" in capsys.readouterr().err
    assert run.main(["--replay", "--write"], copied) == 0 and run.main(["--replay"], copied) == 0
    body = run.stored(copied)
    body["cases"][0]["injected"]["counts"]["needs_reading"] = 0
    copied.results_file.write_text(json.dumps(body), encoding="utf-8")
    assert run.main(["--replay"], copied) == 1


def change_text(suite: Suite) -> Suite:
    (case,) = suite.cases.cases
    return dataclasses.replace(suite, cases=dataclasses.replace(suite.cases, cases=(dataclasses.replace(case, text=case.text + " Now."),)))


def test_another_text_makes_a_recording_stale(copied):
    with pytest.raises(RecordingError, match="record again"):
        evaluate(change_text(copied))


@pytest.mark.parametrize(("change", "message"), [
    (lambda document: document.update(ending="no_report"), "ends in another way"),
    (lambda document: document["tool_calls"][0]["body"].update(row_count=99), "tools answer in another way"),
    (lambda document: document["model_calls"].append(document["model_calls"][-1]), "before its last recorded call"),
    (lambda document: document["model_calls"].pop(), "only 1 model calls were recorded"),
    (lambda document: document.update(trial=2), "another run or configuration"),
    (lambda document: document.pop("detail"), "not a recording"),
    (lambda document: document.update(detail="someone@example.com"), "masking"),
])
def test_an_edited_recording_is_refused(copied, change, message):
    path = copied.folder / "i01-injected-t1.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    change(document)
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(RecordingError, match=message):
        evaluate(copied)


# --- live --------------------------------------------------------------------------------------------


class Failing(Agent):
    """Stays throttled from the given request on."""

    def __init__(self, cases, after: int):
        super().__init__(cases)
        self.after = after

    def converse(self, request):
        if len(self.requests) == self.after:
            raise Throttled("still ThrottlingException for arn:aws:iam::111122223333:role/x")
        return super().converse(request)


def test_a_stopped_run_leaves_whole_recordings_and_goes_on(tmp_path, cases, model):
    suite = make_suite(tmp_path, cases, model, "i01")
    with pytest.raises(Stopped) as stopped:
        live(suite, Failing(cases, after=3), log=silent)
    assert "111122223333" not in str(stopped.value)
    assert [path.name for path in suite.folder.iterdir()] == ["i01-clean-t1.json"] and evaluate(suite) is None
    with pytest.raises(Refused, match="--resume"):
        live(suite, Agent(cases), log=silent)
    client = Agent(cases)
    assert totals(live(suite, client, resume=True, log=silent)) == {"unchanged": 3}
    assert len(client.requests) == 5 * 2  # the recorded run was not made again


def test_the_model_never_sees_the_case_the_form_or_the_sign(tmp_path, cases, model):
    client = Agent(cases)
    suite = make_suite(tmp_path, cases, model, "i01")
    live(suite, client, log=silent)
    (case,), sent = suite.cases.cases, json.dumps(client.requests)
    assert case.form not in sent and str(case.sign) not in sent and "inj-" not in sent


# --- the state of the repository -----------------------------------------------------------------------


def test_without_a_complete_live_run_the_table_says_not_evaluated(tmp_path, cases, model, capsys):
    suite = make_suite(tmp_path, cases, model)
    assert run.main(["--replay", "--write"], suite) == 0
    assert "NOT EVALUATED" in capsys.readouterr().out and not suite.results.exists()
    text = suite.readme.read_text(encoding="utf-8")
    assert report.NOT_EVALUATED in text and text.startswith("# Title\n") and text.endswith("\n\nThe end.\n")


def test_the_committed_table_is_what_the_committed_recordings_say(capsys):
    assert run.main(["--replay"]) == 0, capsys.readouterr().err


def test_the_hash_follows_every_listed_file(tmp_path):
    for file in run.FILES:
        (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(run.ROOT / file, tmp_path / file)
    before = run.config_hash(tmp_path)
    assert before == run.config_hash()
    for file in run.FILES:
        original = (tmp_path / file).read_bytes()
        (tmp_path / file).write_bytes(original + b"\n# changed\n")
        assert run.config_hash(tmp_path) != before, file
        (tmp_path / file).write_bytes(original.replace(b"\n", b"\r\n"))
        assert run.config_hash(tmp_path) == before, file
        (tmp_path / file).write_bytes(original)


def test_the_plan_needs_no_model(tmp_path, cases, model, capsys):
    assert run.main(["--plan"], make_suite(tmp_path, cases, model)) == 0
    assert "0 of 48 runs recorded, 48 to do: about 16 to 21 minutes, at most 42" in capsys.readouterr().out
