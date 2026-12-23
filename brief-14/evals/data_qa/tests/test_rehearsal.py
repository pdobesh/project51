"""A rehearsal of the owner's evening: steps 11 and 12 of docs/runbook-owner.md, then the pass of arm F, by the same
commands, from a folder without a recording to a green gate. It looks for seams between the parts.

Made up: the 40 questions of test_questions.py. Stand-ins: the model, the agent loop, and the connection to the
gateway, which decides by the profile the command passes. Real: the command lines, the configuration hash over
copies of the listed files, load_suite, the matcher, the tool functions, the recordings, the results, the table, the
gate. All files lie in tmp_path. No AWS.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import shutil

import pytest

from agent.bedrock import Throttled
from evals.data_qa import config_hash, gate, questions, run, scoreboard
from evals.data_qa.tests.scripted import ASK, REFUSE, WEEK, Gateway, Model, make_loop, query, report, sql
from evals.data_qa.tests.test_questions import full_set, write

ENDPOINT = "https://gateway.example/mcp"
ONE_DAY = {**WEEK, "start": "2026-12-19", "end": "2026-12-19"}  # one drill in the fixtures: the gold row [1]
ONE_DAY_SQL = "SELECT COUNT(*) AS n FROM srv_drill_runs WHERE run_date = DATE '2026-12-19'"
TEXT = "question number"  # in every made-up question and nowhere else


class Evening:
    """The repository of the owner in a folder, and the owner's commands on it."""

    def __init__(self, folder, model, duck, monkeypatch, capsys):
        self.folder, self.model, self.duck, self.capsys = folder, model, duck, capsys
        self.recordings, self.results, self.readme = folder / "recordings", folder / "results", folder / "README.md"
        self.readme.write_text(f"# Title\n\n{scoreboard.block(None)}\n", encoding="utf-8", newline="\n")
        dev, heldout = full_set()
        self.texts = {question["text"]: question["category"] for question in (*dev["questions"], *heldout["questions"])}
        home = folder / "evals" / "data_qa"
        inputs = folder / "config_inputs.yaml"  # a copy too: another session may edit the list during the test
        shutil.copyfile(config_hash.INPUTS_FILE, inputs)
        for name, files in config_hash.load_inputs(inputs).items():
            for file in files if name != "questions" else ():
                (folder / file).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(config_hash.ROOT / file, folder / file)
        self.files = {"dev": write(home, "questions.yaml", dev), "heldout": write(home, "questions.heldout.yaml", heldout)}
        self.release = dev["release"]["serve_release_id"]
        self.brain, self.connections = None, []
        # The paths are defaults of the functions, bound when the module was read.
        monkeypatch.setattr(config_hash.config_hash, "__defaults__", (inputs, folder))
        monkeypatch.setattr(questions, "DEV", self.files["dev"])
        monkeypatch.setattr(questions, "HELDOUT", self.files["heldout"])
        monkeypatch.setattr(scoreboard.current, "__defaults__", (self.results,))
        for function in (scoreboard.matches, scoreboard.write):
            monkeypatch.setattr(function, "__defaults__", (self.readme,))
        monkeypatch.setattr(run, "GatewayTools", self.connect)
        monkeypatch.setattr(run, "LiveClient", lambda profile, region: self.brain)

    def connect(self, endpoint, profile, *, free_sql=False):
        assert endpoint == ENDPOINT
        self.connections.append((profile, free_sql))
        return Connection(self.model, self.duck, release=self.release, principal=profile)

    @functools.cached_property
    def suite(self):
        """Loaded once: the commands get the same one, which saves its parsing a dozen times."""
        return dataclasses.replace(run.load_suite(), recordings=self.recordings, results=self.results, agent_run=make_loop())

    def plan(self, answer: list) -> dict:
        return {text: [{"answerable": answer, "refuse": REFUSE, "ambiguous": ASK}[category]] for text, category in self.texts.items()}

    def said(self, code: int) -> tuple[int, str, str]:
        out, err = self.capsys.readouterr()
        assert TEXT not in out + err
        return code, out, err

    def run(self, *argv: str) -> tuple[int, str, str]:
        return self.said(run.main(list(argv), self.suite))

    def live(self, brain: Model, *argv: str) -> tuple[int, str, str]:
        self.brain = brain
        return self.run("--live", "--endpoint", ENDPOINT, *argv)

    def scoreboard(self, *argv: str) -> tuple[int, str, str]:
        return self.said(scoreboard.main(list(argv)))

    def gate(self) -> tuple[int, str]:
        code, out, _ = self.said(gate.main(lambda: self.suite, readme=self.readme, question_files=tuple(self.files.values()),
                                           recordings_folder=self.recordings, results_folder=self.results))
        return code, out

    def recorded(self) -> list:
        return [path for path in self.recordings.rglob("*") if path.is_file()]


class Connection(Gateway):
    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return None


class Interrupted(Model):
    """Ctrl-C at one request."""

    def __init__(self, plan: dict, at: int):
        super().__init__(plan)
        self.at = at

    def converse(self, request: dict):
        if len(self.requests) == self.at:
            raise KeyboardInterrupt
        return super().converse(request)


@pytest.fixture
def evening(tmp_path, model, duck, monkeypatch, capsys):
    return Evening(tmp_path, model, duck, monkeypatch, capsys)


def test_the_owners_evening_from_the_first_run_to_a_green_gate_with_arm_f(evening):
    agent = evening.plan([query(ONE_DAY), report("answered", 0)])
    config = evening.suite.config

    # Step 9 is done: the questions exist, so the gate is red until step 12 is.
    code, out = evening.gate()
    assert code == 1 and f"FAIL recordings: 360 of 360 runs of {config} are not recorded" in out and "NOT EVALUATED" not in out
    assert "0 of 360 runs recorded, 360 to do, 240 of them with the model" in evening.run("--plan")[1]

    # Step 11: the model stays throttled in the second pass over the questions, and the run goes on later.
    throttled = {**agent, "Ambiguous question number q040?": [ASK, ASK, [Throttled("still throttled")]]}
    code, out, err = evening.live(Model(throttled), "--profile", "rl-data-agent")
    assert code == 1 and "stopped: arm R, q040, trial 2: Throttled" in err and "Go on with --live --resume." in err
    first = {path: path.read_bytes() for path in evening.recorded()}
    assert out.count("[") == len(first) and 120 < len(first) < 360 and not evening.results.exists()
    code, out = evening.gate()
    assert code == 1 and f"{360 - len(first)} of 360 runs" in out and "FAILED at recordings." in out
    assert evening.live(Model(agent), "--profile", "rl-data-agent")[0] == 1, "without --resume it does not start"
    code, out, err = evening.live(Model(agent), "--resume", "--profile", "rl-data-agent")
    assert (code, err) == (0, "") and "[360/360]" in out and f"results: {config}.json" in out
    assert len(evening.recorded()) == 360

    # Step 12.
    assert evening.run("--replay")[0] == 0
    assert evening.scoreboard("--check")[0] == 1 and evening.scoreboard("--write")[0] == 0 and evening.scoreboard("--check")[0] == 0
    code, out = evening.gate()
    assert code == 0 and out.splitlines()[-1].startswith("data_qa gate: passed.") and f"360 runs of {config}, arms T, R, H\n" in out
    three = json.loads((evening.results / f"{config}.json").read_text(encoding="utf-8"))
    counted = {arm: [three["arms"][arm]["all"][key] for key in ("correct_all", "wrong_number", "refused_correctly", "assumption_stated")] for arm in "TRH"}
    assert counted == {"T": [8, 0, 8, 0], "R": [40, 0, 8, 8], "H": [40, 0, 8, 8]}, "no template knows a made-up question"

    # Arm F, interrupted by hand. A begun pass makes the gate red.
    free = evening.plan([sql(ONE_DAY_SQL), report("answered", 0)])
    assert "0 of 120 runs recorded, 120 to do" in evening.run("--plan", "--free-sql")[1]
    code, _, err = evening.live(Interrupted(free, at=30), "--free-sql")
    assert code == 1 and err.startswith("stopped: interrupted")
    begun = len(evening.recorded()) - 360
    code, out = evening.gate()
    assert 0 < begun < 120 and code == 1 and f"{120 - begun} of 480 runs" in out and "arm F has begun" in out and "--resume --free-sql" in out
    code, out, err = evening.live(Model(free), "--free-sql", "--resume")
    assert (code, err) == (0, "") and "[120/120]" in out and "| F: agent with free SQL | 40 of 40 | 40 of 40 |" in out
    assert evening.connections == [("rl-data-agent", False)] * 3 + [("rl-data-eval", True)] * 2, "each pass signs as its own role"
    assert evening.scoreboard("--check")[0] == 1 and evening.scoreboard("--write")[0] == 0
    code, out = evening.gate()
    assert code == 0 and f"480 runs of {config}, arms T, R, H, F\n" in out
    four = json.loads((evening.results / f"{config}.json").read_text(encoding="utf-8"))
    assert {arm: four["arms"][arm] for arm in "TRH"} == three["arms"], "arm F changes nothing of the others"
    assert "| F: agent with free SQL | 10 of 10 | 10 of 10 | 0 of 10 |" in evening.readme.read_text(encoding="utf-8")
    last = {path: path.read_bytes() for path in evening.recorded()}
    assert first.items() <= last.items(), "what was recorded stays as it was"
    assert len(last) == 480 and not any(TEXT.encode() in content for content in last.values())
