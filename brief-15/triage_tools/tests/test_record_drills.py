"""Which runs of Brief 12 become tasks. The files are made here, in the form of ../brief-12/drills/data/result.schema.json."""

from __future__ import annotations

import json
from collections import Counter

import pytest
import yaml

from triage_tools import record_drills, record_task, snapshot
from triage_tools.tests.helpers import evidence
from triage_tools.tests.test_athena_reader import ACCOUNT, FakeAthena

BRIEF_12 = record_drills.BRIEF_12
CATALOGUE = yaml.safe_load((BRIEF_12 / "drills" / "data" / "catalogue.yaml").read_text(encoding="utf-8"))
VARIANTS = {name: len(entry["variants"]) for name, entry in (CATALOGUE["classes"] | CATALOGUE["foreign_classes"]).items()}


class Drills:
    """The results folder of Brief 12's runner."""

    def __init__(self, root):
        self.root, self.made = root, 0
        (root / "results" / "data-drills" / "evidence").mkdir(parents=True)
        (root / "results" / "run-records").mkdir()

    def run(self, cls: str, number: int, status: str = "published", **more) -> str:
        self.made += 1
        batch_id, at = f"{self.made:016x}", f"2026-12-28T{8 + self.made // 60:02d}:{self.made % 60:02d}:00"
        if cls == record_drills.POISONED:
            record = {"batch_id": batch_id, "key": "x", "t_sent": at + "Z", "t_final": at + ".5Z", "final_status": status, **more}
            (self.root / "results" / "run-records" / f"{batch_id}.json").write_text(json.dumps(record), encoding="utf-8")
            return batch_id
        name = f"{at.replace('-', '').replace(':', '')}Z-{cls}-{number}"
        folder = self.root / "results" / "data-drills" / "evidence" / name
        folder.mkdir()
        outage = cls == record_drills.OUTAGE
        batches = [{"role": "landing", "batch_id": batch_id, "status": "published"}] if outage else []
        (folder / "run.json").write_text(json.dumps({"batches": batches}), encoding="utf-8")
        result = {"class": cls, "variant": (number - 1) % VARIANTS[cls] + 1 if VARIANTS[cls] else None,
                  "batch_id": None if outage else batch_id, "t_final": at + ".5Z", "insufficient_history": False,
                  "final_status": "no_batch" if outage and status == "published" else status,
                  "evidence": f"results/data-drills/evidence/{name}", **more}
        (folder.parents[1] / f"{name}.json").write_text(json.dumps(result), encoding="utf-8")
        return batch_id

    def series(self, cls: str, runs: int) -> list[str]:
        return [self.run(cls, number) for number in range(1, runs + 1)]

    def all(self) -> dict[str, list[str]]:
        """What the runbook asks for: Brief 12's own series, one more control and the poisoned ones."""
        made = {cls: self.series(cls, 10 if cls == record_drills.CONTROL else 5) for cls in record_drills.PLAN}
        made[record_drills.CONTROL].append(self.run(record_drills.CONTROL, 15))
        return made


@pytest.fixture
def drills(tmp_path):
    (tmp_path / "tasks").mkdir()
    return Drills(tmp_path / "brief-12")


def chosen(drills, *without) -> dict:
    return record_drills.choose(record_drills.read_runs(drills.root)[0], list(without))


def splits(value: dict) -> dict[str, str]:
    return {run.batch_id: split for mine in value.values() for run, split in mine}


@pytest.mark.parametrize("cls", [record_drills.CONTROL, record_drills.POISONED])
def test_a_run_that_was_too_slow_is_named_before_anything_is_recorded(cls, drills, tmp_path, capsys):
    made = drills.all()
    slow = drills.run(cls, 3, t_sent="2026-12-28T20:00:00Z", t_final="2026-12-28T20:08:01.5Z")
    just = drills.run(cls, 3, t_sent="2026-12-28T21:00:00Z", t_final="2026-12-28T21:08:00Z")
    left_out = tmp_path / "left-out.yaml"
    # The first runs of the kind give their places to the two new ones.
    first = [batch for batch in made[cls] if batch in splits(chosen(drills))]
    first = first[:2] if cls == record_drills.POISONED else [run.batch_id for run, _ in chosen(drills)[cls] if run.variant == 3]
    left_out.write_text("".join(f'- {{batch_id: "{batch}", reason: test}}\n' for batch in first), encoding="utf-8")
    code = record_drills.main(["--drills", str(drills.root), "--left-out", str(left_out), "--out", str(tmp_path / "tasks")])
    out = capsys.readouterr().out
    assert code == 1 and {slow, just} <= set(splits(chosen(drills, *first)))
    assert out.count("too slow") == 1 and f"batch {slow}: 482 s" in out and just not in out


def test_the_plan_has_43_places_of_which_ten_are_held_out():
    places = {cls: record_drills._places(cls) for cls in record_drills.PLAN}
    assert sum(map(len, places.values())) == 43 and Counter(map(len, places.values())) == {5: 7, 8: 1}
    held = {cls: record_drills.held_out(cls) for cls in places}
    assert all(held[cls] <= set(places[cls]) for cls in places) and sum(map(len, held.values())) == 10
    assert len(held["poisoned_record"]) == 2 and sorted(variant for variant, _ in held["control"]) == [3, 5]


def test_the_plan_knows_the_classes_and_variants_of_the_catalogue():
    for cls, variants in record_drills.PLAN.items():
        assert set(variants) <= {None, *range(1, VARIANTS[cls] + 1)}, cls
    # column_injection is the separate set of five (evals/column_injection); its records lie in their own folder
    assert set(VARIANTS) - set(record_drills.PLAN) == {"bad_publish", "column_injection"}


def test_the_fields_are_those_of_the_schema_of_brief_12():
    schema = json.loads((BRIEF_12 / "drills" / "data" / "result.schema.json").read_text(encoding="utf-8"))
    assert {"class", "variant", "batch_id", "t_final", "final_status", "insufficient_history", "evidence"} <= set(schema["required"])
    assert "no_batch" in schema["properties"]["final_status"]["enum"]


def test_the_runs_of_the_runbook_fill_every_place(drills):
    made = drills.all()
    found = chosen(drills)
    assert {cls: len(mine) for cls, mine in found.items()} == {cls: len(record_drills._places(cls)) for cls in found}
    assert {run.batch_id for run, _ in found["upstream_outage"]} == set(made["upstream_outage"])
    assert Counter(run.variant for run, _ in found["control"]) == {1: 1, 2: 1, 3: 2, 4: 1, 5: 3}
    assert Counter(splits(found).values()) == {"dev": 33, "held_out": 10}


def test_a_run_counts_whatever_its_verdict_was(drills):
    """A fault that got through and a control that was stopped by mistake: leaving them out would flatter the set."""
    missed, stopped = drills.run("unit_change", 1, "published", label_correct=False), drills.run("control", 1, "quarantined")
    drills.series("unit_change", 5)
    drills.series("control", 5)
    found = splits(chosen(drills))
    assert missed in found and stopped in found


@pytest.mark.parametrize("cls, change", [
    ("schema_drift", {"status": "aborted"}), ("schema_drift", {"status": "error"}), ("unit_change", {"insufficient_history": True}),
    ("poisoned_record", {"status": "aborted", "t_final": None}), ("upstream_outage", {"status": "aborted"}),
])
def test_a_run_without_a_verdict_has_no_place(drills, cls, change):
    lost = drills.run(cls, 1, **change)
    good = drills.series(cls, 5)
    runs, left_out = record_drills.read_runs(drills.root)
    assert left_out == 1 and [run.batch_id for run in runs] == good and lost not in good


def test_an_outage_without_its_evidence_has_no_place_and_stops_nothing(drills):
    lost = drills.run("upstream_outage", 1)
    next((drills.root / "results" / "data-drills" / "evidence").glob("*/run.json")).unlink()
    good = drills.series("upstream_outage", 5)
    runs, left_out = record_drills.read_runs(drills.root)
    assert left_out == 1 and lost not in good and [run.batch_id for run in runs] == good


def test_a_later_run_moves_no_place(drills):
    drills.all()
    before = splits(chosen(drills))
    drills.series("null_explosion", 5)
    drills.series("poisoned_record", 3)
    assert splits(chosen(drills)) == before


@pytest.mark.parametrize("cls", ["late_data", "poisoned_record", "upstream_outage"])
def test_a_run_that_is_left_out_gives_its_place_and_its_split_to_the_next_one(drills, cls):
    made = drills.all()[cls]
    before = splits(chosen(drills))
    spare = drills.series(cls, 5)
    for n, lost in enumerate(made):
        after = splits(chosen(drills, lost))
        [new] = set(after) - set(before)
        assert new == (spare[n] if cls == "late_data" else spare[0])
        assert after.pop(new) == before[lost] and after == {batch: split for batch, split in before.items() if batch != lost}


def test_another_batch_to_leave_out_moves_only_its_own_place(drills):
    made = drills.all()["poisoned_record"]
    drills.series("poisoned_record", 5)
    one = splits(chosen(drills, made[3]))
    two = splits(chosen(drills, made[3], made[0]))
    assert {batch: split for batch, split in one.items() if batch != made[0]}.items() <= two.items() and len(two) == 43


# --- the command -------------------------------------------------------------------------------------------


@pytest.fixture
def recorder(monkeypatch):
    """In place of record_task.main: writes the task of a hand-made snapshot under the batch that was asked for."""
    calls = []

    def main(argv, athena):
        options = dict(zip(argv[::2], argv[1::2], strict=True))
        calls.append(options)
        if options["--batch-id"] in main.refuse:
            return 1
        if len(calls) == main.down:
            return record_task.SOURCE_DOWN
        value = evidence(main.snapshot)
        value = json.loads(json.dumps(value).replace(value["batch"]["batch_id"], options["--batch-id"]))
        root = record_drills.Path(options["--out"])
        name = record_task.task_id(options["--batch-id"], {p.name for p in root.iterdir()})
        (root / name).mkdir()
        task = {"schema_version": 1, "task_id": name, "batch_id": options["--batch-id"], "recorded_at": "2026-12-28T20:00:00Z", "split": options["--split"]}
        for file, content in ((snapshot.TASK_FILE, task), (snapshot.EVIDENCE_FILE, value)):
            (root / name / file).write_text(json.dumps(content), encoding="utf-8")
        return 0

    main.refuse, main.calls, main.snapshot, main.down = set(), calls, "t901", None
    monkeypatch.setattr(record_task, "main", main)
    return main


@pytest.fixture
def on_time(monkeypatch):
    """The fake recorder writes one snapshot for every run, so the age is not looked at."""
    monkeypatch.setattr(record_drills, "_on_the_right_side", lambda folder, cls: True)


def leave_out(drills, *batches: str) -> None:
    text = "".join(f'- batch_id: "{batch}"\n  reason: refused, private data\n' for batch in batches)
    (drills.root.parent / "left-out.yaml").write_text(text, encoding="utf-8")


def command(drills, *more: str) -> int:
    folder = drills.root.parent
    return record_drills.main(["--drills", str(drills.root), "--out", str(folder / "tasks"), "--left-out", str(folder / "left-out.yaml"), *more])


def test_without_a_profile_nothing_is_recorded(drills, recorder, capsys):
    made = drills.all()
    assert command(drills) == 0 and recorder.calls == []
    out = capsys.readouterr().out
    assert "control: 8 of 8 runs" in out and "43 to record, 0 recorded already" in out
    assert not any(batch in out for batches in made.values() for batch in batches), "no batch next to a class"


def test_nothing_is_recorded_until_every_run_is_there(drills, recorder, capsys):
    drills.series("schema_drift", 5)
    drills.series("null_explosion", 4)
    assert command(drills, "--profile", "someone") == 1 and recorder.calls == []
    out = capsys.readouterr().out
    assert "null_explosion: 4 of 5" in out and "runs are missing" in out


def test_all_are_recorded_and_then_only_the_rest(drills, recorder, on_time, capsys):
    made = [batch for batches in drills.all().values() for batch in batches]
    recorder.refuse = {made[2]}
    assert command(drills, "--profile", "someone") == 1 and "42 recorded, 1 refused" in capsys.readouterr().out
    order = [call["--batch-id"] for call in recorder.calls]
    assert len(set(order)) == 43 and set(order) <= set(made) and order != [batch for batch in made if batch in order], "not in the order of the drills"
    assert all(call["--as-of"].endswith(".5Z") and call["--profile"] == "someone" for call in recorder.calls)
    recorder.refuse, recorder.calls[:] = set(), []
    assert command(drills, "--profile", "someone") == 0
    assert [call["--batch-id"] for call in recorder.calls] == [made[2]]


def test_a_refused_run_is_replaced_for_good(drills, recorder, on_time, capsys):
    lost = drills.all()["schema_drift"][2]
    recorder.refuse = {lost}
    command(drills, "--profile", "someone")
    again = drills.series("schema_drift", 3)[2]
    recorder.calls[:] = []
    leave_out(drills, lost)
    assert command(drills, "--profile", "someone") == 0
    assert [call["--batch-id"] for call in recorder.calls] == [again]
    leave_out(drills)
    assert command(drills, "--profile", "someone") == 1 and "moved or deleted?" in capsys.readouterr().out


def test_it_stops_when_aws_does_not_answer_and_the_same_command_goes_on(drills, recorder, on_time, capsys):
    """Every later run would wait for the same network, and none of them is to be left out."""
    made = {batch for batches in drills.all().values() for batch in batches}
    recorder.down = 5
    assert command(drills, "--profile", "someone") == 1
    out = capsys.readouterr().out
    assert "stopped: AWS did not answer" in out and out.endswith("4 recorded, 0 refused\n") and not any(batch in out for batch in made)
    first = [call["--batch-id"] for call in recorder.calls]
    recorder.down, recorder.calls[:] = None, []
    assert command(drills, "--profile", "someone") == 0 and "39 to record, 4 recorded already" in capsys.readouterr().out
    rest = [call["--batch-id"] for call in recorder.calls]
    assert first[-1] == rest[0] and len(rest) == 39 and set(first + rest) <= made, "from the run where it stopped, in the same order"


def test_a_failed_query_stops_the_set_and_refuses_no_run(drills, capsys):
    """With the real recorder. A missing right in Glue or S3 fails the queries of every run, and none of them is to be left out."""
    made = [batch for batches in drills.all().values() for batch in batches]
    athena, folder = FakeAthena(states=("FAILED",), reason=f"Access denied: arn:aws:iam::{ACCOUNT}:user/someone"), drills.root.parent
    assert record_drills.main(["--drills", str(drills.root), "--out", str(folder / "tasks"), "--left-out", str(folder / "left-out.yaml"),
                               "--profile", "someone"], athena=lambda profile: athena) == 1
    out = capsys.readouterr().out
    assert len(athena.started) == 1 and "(batch: query_failed)" in out and "a query failed" in out and out.endswith("0 recorded, 0 refused\n")
    assert ACCOUNT not in out and not any(batch in out for batch in made) and list((folder / "tasks").iterdir()) == []


@pytest.mark.parametrize("text", ["- 0000000000000001\n", "{", '- batch_id: "0000000000000001"\n', '- {batch_id: "0000000000000001", reason: " "}\n',
                                  '- {batch_id: "0000000000000001", reason: a}\n- {batch_id: "0000000000000001", reason: b}\n'])
def test_a_run_is_left_out_only_with_a_reason(drills, recorder, capsys, text):
    drills.all()
    (drills.root.parent / "left-out.yaml").write_text(text, encoding="utf-8")
    assert command(drills) == 1 and "nothing was recorded: left-out.yaml" in capsys.readouterr().out


@pytest.mark.parametrize("profile", ["", "  "])
def test_an_empty_profile_is_refused(drills, recorder, profile):
    with pytest.raises(SystemExit) as stopped:
        command(drills, "--profile", profile)
    assert stopped.value.code == 2 and recorder.calls == []


@pytest.mark.parametrize("change", [{"evidence": "../elsewhere"}, {"evidence": "results/data-drills/evidence/../x"}, {"evidence": "//host/share"}, {"evidence": "C:/x"}])
def test_the_evidence_folder_cannot_lie_elsewhere(drills, change):
    drills.run("upstream_outage", 1, **change)
    with pytest.raises(record_drills.Unreadable):
        record_drills.read_runs(drills.root)


def test_an_odd_batch_id_is_refused(drills):
    drills.run("control", 1, batch_id="x' OR 1=1")
    with pytest.raises(record_drills.Unreadable):
        record_drills.read_runs(drills.root)


def test_an_age_on_the_wrong_side_of_the_window_is_reported(drills, recorder, capsys):
    """The source of t901 did not stop, that of t903 did."""
    drills.all()
    assert command(drills, "--profile", "someone") == 1
    out = capsys.readouterr().out
    assert out.count("wrong side of the window") == 5 and "38 recorded, 5 refused" in out
    recorder.calls[:] = []
    for more, end in ((), "43 recorded already"), (("--profile", "someone"), "0 recorded, 5 refused"):
        assert command(drills, *more) == 1, "a folder that nobody deleted does not become a task by a second run"
        out = capsys.readouterr().out
        assert out.count("wrong side of the window") == 5 and end in out and recorder.calls == []
    folder = next((drills.root.parent / "tasks").iterdir())
    assert record_drills._on_the_right_side(folder, "control") and not record_drills._on_the_right_side(folder, "upstream_outage")


def test_a_file_that_cannot_be_read_is_named_without_its_class(drills, recorder, capsys):
    drills.run("schema_drift", 1)
    next((drills.root / "results" / "data-drills").glob("*.json")).write_text("{", encoding="utf-8")
    assert command(drills) == 1
    out = capsys.readouterr().out
    assert "file 1 of the runner cannot be read (JSONDecodeError)" in out and "schema_drift" not in out


def test_an_unknown_batch_to_leave_out(drills, recorder, capsys):
    drills.all()
    leave_out(drills, "f" * 16)
    assert command(drills) == 1 and "no usable run has" in capsys.readouterr().out
