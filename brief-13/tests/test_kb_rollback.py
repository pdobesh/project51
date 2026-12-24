"""The owner's rollback tool against a fake AWS in which a new pointer reaches the search after a delay."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import types

import pytest

from kb import build_index, contract, release
from tests.fake_aws import ACCOUNT, AwsError, Corpus, FakeAws
from tools import kb_rollback

TEXTS = {"a": ["start the timer", "check the disk"], "b": ["restart the pod now"]}
READS = {"get_parameter", "list_objects_v2", "get_index", "list_vectors", "get_object", "invoke"}
BASE = ["--profile", "owner"]


class Lab(FakeAws):
    """Versions 1 to 3 are releases, 4 is the drill, and 3 is live. Time passes only in calls and waits."""

    WRITE, QUESTION = 0.1, 0.3  # seconds that a call takes

    def __init__(self, built: FakeAws) -> None:
        super().__init__()
        self.objects = dict(built.objects)
        self.indexes = {name: dict(vectors) for name, vectors in built.indexes.items()}
        self.now, self.delay, self.enabled = 1000.0, 0.0, True
        self.go_live(3)

    def go_live(self, version: int) -> None:
        self.pointer = str(version)
        self.seen = [(0.0, self.pointer)]  # (from when the search sees it, value)

    def aws(self) -> build_index.Aws:
        client = super().aws()
        client.sleep = self.wait
        return client

    def wait(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds

    def put_parameter(self, **request):
        super().put_parameter(**request)
        self.now += self.WRITE
        self.seen.append((self.now + self.delay, request["Value"]))

    def invoke(self, **request):
        self._call("invoke", request)
        assert request["FunctionName"] == "rl-data-fn-kb-search"
        version = next(value for since, value in reversed(self.seen) if since <= self.now)
        self.now += self.QUESTION
        if self.enabled:
            answer = {"status": "ok", "index_version": int(version), "results": []}
        else:
            answer = {"status": "disabled", "message": "kb disabled"}
        return {"Payload": io.BytesIO(json.dumps(answer).encode())}

    def written(self) -> list[str]:
        return [request["Value"] for name, request in self.calls if name == "put_parameter"]


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> FakeAws:
    fake, corpus = FakeAws(), Corpus(tmp_path_factory.mktemp("docs"), TEXTS)
    for version in (1, 2, 3, 4):
        kind = "drill" if version == 4 else "release"
        build_index.build(fake.aws(), version, corpus.chunks, corpus.documents, corpus.folder, kind=kind)
    for version, previous in ((2, 1), (3, 2)):  # v1 was made live by hand, as in PLAN.md
        body = json.dumps({"version": version, "previous_version": previous}).encode()
        fake.objects[release.released_key(version)] = body
    return fake


@pytest.fixture
def lab(built) -> Lab:
    return Lab(built)


def run(lab: Lab, *argv: str) -> int:
    return kb_rollback.main([*BASE, *argv], lab.aws(), lambda: lab.now)


# --- the rules of a tool that only the owner runs -------------------------------------------------


def test_without_yes_nothing_is_changed_and_the_plan_is_shown(lab, capsys, tmp_path):
    assert run(lab, "--to", "2", "--repeat", "5", "--json", str(tmp_path / "out.json")) == 0
    out = capsys.readouterr().out
    assert "Live now: v3" in out and "v3 -> v2" in out and "Nothing was changed" in out
    assert "measured 5 times" in out and "v3 becomes live again 4 times" in out
    assert "a release with 3 chunks of 2 documents" in out
    assert lab.pointer == "3" and {name for name, _ in lab.calls} <= READS
    assert not (tmp_path / "out.json").exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["--to", "2", "--yes"],  # no profile
        [*BASE, "--yes"],  # no version
        [*BASE, "--to", "2", "--ye"],
        [*BASE, "--to", "2", "--y"],
        ["--prof", "owner", "--to", "2", "--yes"],
        [*BASE, "--to", "2", "--rep", "2", "--yes"],
        [*BASE, "--to", "4", "--dril", "--yes"],
        [*BASE, "--to", "0", "--yes"],
        [*BASE, "--to", "v2", "--yes"],
        [*BASE, "--to", "2", "--repeat", "0", "--yes"],
    ],
)
def test_a_wrong_command_line_reaches_nothing(lab, argv, capsys):
    with pytest.raises(SystemExit) as stopped:
        kb_rollback.main(argv, lab.aws(), lambda: lab.now)
    assert stopped.value.code == 2 and lab.calls == []


def test_the_named_profile_is_used(monkeypatch):
    seen = []
    monkeypatch.setitem(
        sys.modules, "boto3", types.SimpleNamespace(setup_default_session=lambda **session: seen.append(session))
    )
    monkeypatch.setattr(build_index, "connect", lambda: seen.append("connect") or "clients")
    assert kb_rollback.connect("owner") == "clients"
    assert seen == [{"profile_name": "owner"}, "connect"], "the profile is set before the first client"


def test_it_runs_as_a_script_from_any_folder(tmp_path):
    script = contract.ROOT / "tools" / "kb_rollback.py"
    done = subprocess.run([sys.executable, str(script), "--help"], cwd=tmp_path, capture_output=True, text=True)
    assert done.returncode == 0 and "--profile" in done.stdout, done.stderr


# --- the measurement ------------------------------------------------------------------------------


def test_one_switch_is_measured_from_the_write_to_the_first_right_answer(lab, capsys):
    lab.delay = 1.0
    assert run(lab, "--to", "2", "--yes") == 0
    # The write takes 0.1 s and is seen 1.0 s later. Questions start at 0.1, 0.6 and 1.1 s and take 0.3 s.
    out = capsys.readouterr().out
    assert "v3 -> v2: 1.40 s, question 3" in out
    assert out.rstrip().endswith("Live now, read back from the pointer: version 2.")
    assert lab.written() == ["2"] and lab.waits == [kb_rollback.PAUSE] * 2


def test_the_first_question_comes_without_a_wait(lab, capsys):
    assert run(lab, "--to", "2", "--yes") == 0
    assert "v3 -> v2: 0.40 s, question 1" in capsys.readouterr().out
    assert lab.waits == []


def test_repeat_goes_there_and_back_ends_at_the_target_and_reports_every_value(lab, capsys, tmp_path):
    delays = iter([0.0, 0.0, 3.0, 0.0, 1.0])
    write = lab.put_parameter

    def put_parameter(**request):
        lab.delay = next(delays)
        write(**request)

    lab.put_parameter = put_parameter
    assert run(lab, "--to", "2", "--repeat", "3", "--json", str(tmp_path / "out.json"), "--yes") == 0
    assert lab.written() == ["2", "3", "2", "3", "2"] and lab.pointer == "2"
    result = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert result["there"] == {"seconds": [0.4, 3.4, 1.4], "median": 1.4, "min": 0.4, "max": 3.4}
    assert result["back"]["seconds"] == [0.4, 0.4]
    assert [one["to_version"] for one in result["switches"]] == [2, 3, 2, 3, 2]
    assert result["complete"] is True and (result["from_version"], result["to_version"]) == (3, 2)
    assert (
        "Switch to v2, 3 measured: 0.40, 3.40, 1.40 s; median 1.40 s, range 0.40 to 3.40 s" in capsys.readouterr().out
    )


# --- refused before the first write ---------------------------------------------------------------


def no_manifest(lab):
    del lab.objects["kb/manifests/v2.ndjson"]


def no_index(lab):
    del lab.indexes["rl-kb-v2"]


def empty_index(lab):
    lab.indexes["rl-kb-v2"].clear()


def no_summary(lab):
    del lab.objects["kb/manifests/v2.summary.json"]


def never_released(lab):
    del lab.objects[release.released_key(2)], lab.objects[release.released_key(3)]


def search_is_off(lab):
    lab.enabled = False


def search_lags_behind(lab):
    lab.seen = [(0.0, "1")]


def live_already(lab):
    lab.go_live(2)


def no_live_version(lab):
    lab.pointer = "none"


def drill_is_live(lab):
    lab.go_live(4)


@pytest.mark.parametrize(
    ("prepare", "argv", "message"),
    [
        (no_manifest, ["--to", "2"], "no manifest"),
        (no_index, ["--to", "2"], "was deleted"),
        (empty_index, ["--to", "2"], "is empty"),
        (no_summary, ["--to", "2"], "no readable summary"),
        (never_released, ["--to", "2"], "add --unreleased"),
        (search_is_off, ["--to", "2", "--repeat", "2"], "disabled: kb disabled"),
        (search_lags_behind, ["--to", "2", "--repeat", "2"], "It said v1"),
        (live_already, ["--to", "2"], "live already"),
        (no_live_version, ["--to", "2"], "names no version"),
        (None, ["--to", "4"], "add --drill"),
        (drill_is_live, ["--to", "2", "--repeat", "2"], "v4 is not a release"),
        (None, ["--to", "2", "--json", "no/such/folder/out.json"], "folder"),
    ],
)
def test_nothing_is_written_when_the_switch_could_not_end_well(lab, prepare, argv, message, capsys):
    if prepare:
        prepare(lab)
    before = lab.pointer
    assert run(lab, *argv, "--yes") == 2
    assert message in capsys.readouterr().err
    assert lab.written() == [] and lab.pointer == before


def test_a_live_version_that_does_not_answer_is_a_reason_to_go_back(lab, capsys):
    """The index of the live version is gone or its data are bad: exactly then the owner needs this tool."""
    lab.fail["invoke"] = [AwsError("ServiceException")]
    assert run(lab, "--to", "2", "--yes") == 0
    out = capsys.readouterr().out
    assert "v3, but the search function does NOT answer from it. It said error: ServiceException." in out
    assert lab.pointer == "2" and "v3 -> v2: 0.40 s" in out and ACCOUNT not in out


def test_with_the_search_off_the_pointer_moves_and_no_time_is_claimed(lab, capsys):
    search_is_off(lab)
    assert run(lab, "--to", "2", "--yes") == 2
    shown = capsys.readouterr()
    assert "The last answer: disabled: kb disabled" in shown.err and "version 2." in shown.err
    assert " s, question" not in shown.out


def test_a_version_that_was_never_released_needs_its_own_switch(lab, capsys):
    never_released(lab)
    assert run(lab, "--to", "2", "--unreleased", "--yes") == 0
    assert "It was NEVER RELEASED." in capsys.readouterr().out and lab.pointer == "2"


def test_the_version_that_was_live_before_the_first_release_is_in_the_history(lab, capsys):
    assert run(lab, "--to", "1", "--yes") == 0
    assert "It is in the release history." in capsys.readouterr().out and lab.pointer == "1"


# --- a damaged record must not close the way back ---------------------------------------------------

DAMAGE = [b"", b'{"version": 3, "prev', b"\xff\xfe", b"[]", b"null", b"{}", b'{"previous_version": "2"}']
DAMAGE += [b"[" * 100_000]


@pytest.mark.parametrize("body", DAMAGE, ids=range(len(DAMAGE)))
def test_a_damaged_record_of_the_live_version_does_not_stop_the_way_back(lab, body, capsys):
    lab.objects[release.released_key(3)] = body
    assert run(lab, "--to", "2", "--yes") == 0
    out = capsys.readouterr().out
    assert "WARNING: the release record of v3 cannot be read" in out and "It is in the release history." in out
    assert lab.written() == ["2"] and lab.pointer == "2"


def test_a_damaged_record_still_proves_that_its_own_version_was_released(lab, capsys):
    lab.objects[release.released_key(2)] = lab.objects[release.released_key(3)] = b"{"
    assert run(lab, "--to", "2", "--yes") == 0
    out = capsys.readouterr().out
    assert "the release record of v2, v3 cannot be read" in out and "It is in the release history." in out


def test_a_version_that_only_a_damaged_record_names_needs_the_switch_and_the_reason_is_said(lab, capsys):
    lab.objects[release.released_key(2)] = b"{"  # it alone says that v1 was live before
    assert run(lab, "--to", "1", "--yes") == 2
    err = capsys.readouterr().err
    assert "the record of v2 cannot be read" in err and "add --unreleased" in err and "never released" not in err
    assert lab.written() == []
    assert run(lab, "--to", "1", "--unreleased", "--yes") == 0
    out = capsys.readouterr().out
    assert "NOT in the part of the release history that can be read" in out and "NEVER RELEASED" not in out
    assert lab.pointer == "1"


def test_a_record_that_s3_does_not_give_proves_nothing_and_stops_nothing(lab, capsys):
    read = lab.get_object

    def get_object(**request):
        if request["Key"] in {release.released_key(2), release.released_key(3)}:
            raise AwsError("AccessDenied")
        return read(**request)

    lab.get_object = get_object
    assert run(lab, "--to", "2", "--yes") == 2
    assert "the record of v2, v3 cannot be read" in capsys.readouterr().err and lab.written() == []
    assert run(lab, "--to", "2", "--unreleased", "--yes") == 0 and lab.pointer == "2"


@pytest.mark.parametrize("body", [b"{", b"[]", b"\xff"])
def test_a_damaged_summary_needs_the_switch_for_an_unknown_kind(lab, body, capsys):
    lab.objects["kb/manifests/v2.summary.json"] = body
    assert run(lab, "--to", "2", "--yes") == 2
    assert "no readable summary" in capsys.readouterr().err and lab.written() == []
    assert run(lab, "--to", "2", "--drill", "--yes") == 0 and lab.pointer == "2"


def damaged_summary(lab):
    lab.objects["kb/manifests/v2.summary.json"] = b"{"


@pytest.mark.parametrize("prepare", [no_summary, damaged_summary])
def test_the_drill_switch_is_no_way_around_the_gate(lab, prepare, capsys):
    prepare(lab)
    never_released(lab)
    assert run(lab, "--to", "2", "--drill", "--yes") == 2
    assert "never released" in capsys.readouterr().err and lab.written() == []
    assert run(lab, "--to", "2", "--drill", "--unreleased", "--yes") == 0 and lab.pointer == "2"


def test_without_damage_there_is_no_warning(lab, capsys):
    assert run(lab, "--to", "2") == 0
    assert "WARNING" not in capsys.readouterr().out


def test_the_drill_version_needs_its_switch_and_the_way_back_does_not(lab):
    assert run(lab, "--to", "4", "--drill", "--yes") == 0
    assert run(lab, "--to", "2", "--yes") == 0
    assert lab.written() == ["4", "2"]


# --- failures in the middle -----------------------------------------------------------------------


def test_a_version_that_never_answers_ends_at_the_limit(lab, capsys, tmp_path):
    lab.delay = 1e6
    started = lab.now
    assert run(lab, "--to", "2", "--json", str(tmp_path / "out.json"), "--yes") == 2
    err = capsys.readouterr().err
    assert "no answer from v2 within 60 seconds. The last answer: v3" in err
    assert "Live now, read back from the pointer: version 2." in err
    assert 60 <= lab.now - started < 63
    result = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert result["complete"] is False and result["switches"] == [] and result["there"] is None


@pytest.mark.parametrize(("failing_write", "live"), [(2, "2"), (3, "3")])
def test_a_failed_step_says_which_version_is_live(lab, failing_write, live, capsys, tmp_path):
    lab.fail["put_parameter"] = [None] * (failing_write - 1) + [AwsError("TooManyUpdates")]
    assert run(lab, "--to", "2", "--repeat", "3", "--json", str(tmp_path / "out.json"), "--yes") == 1
    shown = capsys.readouterr()
    assert f"Live now, read back from the pointer: version {live}." in shown.err and lab.pointer == live
    assert "TooManyUpdates" in shown.err
    assert "arn:" not in shown.out + shown.err and ACCOUNT not in shown.out + shown.err
    result = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert result["complete"] is False and len(result["switches"]) == failing_write - 1

    lab.fail.clear()
    if live != "2":  # started again, the tool goes on from what is live
        assert run(lab, "--to", "2", "--yes") == 0
    assert lab.pointer == "2"


def test_a_lost_answer_to_the_write_does_not_hide_that_it_happened(lab, capsys):
    write = lab.put_parameter

    def put_parameter(**request):
        write(**request)
        raise TimeoutError(f"arn of {ACCOUNT}")

    lab.put_parameter = put_parameter
    assert run(lab, "--to", "2", "--yes") == 1
    err = capsys.readouterr().err
    assert "version 2." in err and "TimeoutError" in err and ACCOUNT not in err


def test_an_unreadable_pointer_is_said_and_hides_nothing(lab, capsys):
    lab.fail["put_parameter"] = [AwsError("AccessDeniedException")]
    lab.fail["get_parameter"] = [None, None, AwsError("ThrottlingException")]  # the checks, the switch, the end
    assert run(lab, "--to", "2", "--yes") == 1
    err = capsys.readouterr().err
    assert "cannot be read (ThrottlingException): look at /rl/data/kb/index_live" in err
    assert "AccessDeniedException" in err and ACCOUNT not in err


def test_one_failed_question_does_not_lose_the_measurement(lab, capsys):
    lab.fail["invoke"] = [None, AwsError("TooManyRequestsException")]
    assert run(lab, "--to", "2", "--yes") == 0
    assert "question 2" in capsys.readouterr().out and lab.pointer == "2"


def test_ctrl_c_says_which_version_is_live(lab, capsys):
    lab.fail["invoke"] = [None, KeyboardInterrupt()]
    assert run(lab, "--to", "2", "--yes") == 2
    err = capsys.readouterr().err
    assert "version 2." in err and "stopped by hand" in err


def test_a_pointer_moved_by_somebody_else_is_not_overwritten(lab, capsys):
    ask = lab.invoke

    def invoke(**request):
        answer = ask(**request)
        lab.pointer = "1"  # after the checks, before the write
        return answer

    lab.invoke = invoke
    assert run(lab, "--to", "2", "--yes") == 2
    assert "somebody else" in capsys.readouterr().err
    assert lab.written() == [] and lab.pointer == "1"


def test_a_pointer_moved_after_the_last_switch_is_no_success(lab, capsys):
    ask, answers = lab.invoke, []

    def invoke(**request):
        answers.append(ask(**request))
        if len(answers) == 2:  # the check and the first question after the write
            lab.pointer = "1"
        return answers[-1]

    lab.invoke = invoke
    assert run(lab, "--to", "2", "--yes") == 2
    shown = capsys.readouterr()
    assert "version 1." in shown.out and "after the last switch" in shown.err
