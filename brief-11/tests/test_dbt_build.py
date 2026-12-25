"""dbt builds the project on DuckDB over fixtures/raw/ and over changed copies of it. Skipped where dbt is not installed."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from tools import lineage

pytest.importorskip("dbt.adapters.duckdb")
duckdb = pytest.importorskip("duckdb")

ROOT = Path(__file__).resolve().parents[1]
RELEASE = {
    "release_id": "main-7-1", "release_invocation_id": "11111111-2222-3333-4444-55555555555a", "release_commit": "a" * 40,
    "release_started_at": "2026-12-23T10:00:00.000Z", "release_finished_at": "2026-12-23T10:04:30.500Z",
}
# cautious: only the tests whose models are all selected; the others would look for tables that are not built
BUILD = ("build", "--indirect-selection", "cautious")
ALL_EVENTS = "select * from rl_stg.stg_events order by event_id"


class Project:
    """A copy, so that a test can add raw batches."""

    def __init__(self, folder: Path):
        self.folder, self.raw = folder, folder / "fixtures" / "raw"
        shutil.copytree(ROOT / "dbt", folder / "dbt", ignore=shutil.ignore_patterns("target", "logs", "*.duckdb"))
        shutil.copytree(ROOT / "fixtures" / "raw", self.raw)

    def dbt(self, *args: str, **variables) -> tuple[int, str]:
        env = {name: value for name, value in os.environ.items() if not name.startswith(("AWS_", "RL_", "DBT_"))}
        env.update(DBT_PROFILES_DIR=".", DBT_TARGET_PATH="../target", DBT_LOG_PATH="../logs", DBT_SEND_ANONYMOUS_USAGE_STATS="false",
                   NO_COLOR="1", RL_DUCKDB_PATH="../test.duckdb")
        command = [str(Path(sys.executable).with_name("dbt")), *args, "--target", "duckdb", "--vars", json.dumps({"stg_events_external": False, **variables})]
        done = subprocess.run(command, cwd=self.folder / "dbt", env=env, capture_output=True, text=True, encoding="utf-8")
        return done.returncode, done.stdout + done.stderr

    def rows(self, sql: str) -> list[tuple]:
        with duckdb.connect(str(self.folder / "test.duckdb"), read_only=True) as connection:
            return connection.execute(sql).fetchall()

    def events(self) -> list[dict]:
        lines = [line for path in sorted(self.raw.rglob("events.ndjson")) for line in path.read_text(encoding="utf-8").splitlines()]
        return [event for line in lines if (event := json.loads(line))]

    def add_batch(self, batch_id: str, events: list[dict], broken_lines: int = 0) -> None:
        """Events of one source and day. A broken line is an empty object here: every column of its row is null."""
        folder = self.raw / f"source={events[0]['source']}" / f"dt={events[0]['occurred_at'][:10]}" / f"batch={batch_id}"
        folder.mkdir(parents=True)
        lines = [json.dumps({**event, "batch_id": batch_id}, sort_keys=True, separators=(",", ":")) for event in events] + ["{}"] * broken_lines
        (folder / "events.ndjson").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> tuple[Project, str]:
    project = Project(tmp_path_factory.mktemp("built"))
    code, out = project.dbt("build")
    assert code == 0, out[-6000:]
    return project, out


def test_the_build_is_green_and_runs_every_unit_test(built):
    out = built[1]
    done = re.search(r"Done\. PASS=(\d+) WARN=(\d+) ERROR=(\d+) SKIP=(\d+)", out)
    assert done and int(done.group(1)) > 100 and done.groups()[1:] == ("0", "0", "0"), out[-3000:]
    texts = [path.read_text(encoding="utf-8") for path in (ROOT / "dbt" / "models").rglob("*.yml")]
    written = sum(len(re.findall(r"^  - name:", text.split("unit_tests:")[1], re.MULTILINE)) for text in texts if "unit_tests:" in text)
    assert written and re.search(rf"\b{written} unit tests", out)
    assert "Deprecat" not in out


def test_the_manifest_has_iceberg_everywhere_and_only_the_known_databases(built):
    nodes = json.loads((built[0].folder / "target" / "manifest.json").read_text(encoding="utf-8"))["nodes"].values()
    tables = [node for node in nodes if node["resource_type"] in ("model", "seed")]
    assert {node["config"].get("table_type") for node in tables} == {"iceberg"}
    assert {node["schema"] for node in tables} == {"rl_stg", "rl_core", "rl_mart", "rl_ops", "rl_serve"}


def test_the_lineage_page_is_up_to_date(built):
    manifest = json.loads((built[0].folder / "target" / "manifest.json").read_text(encoding="utf-8"))
    assert (ROOT / "docs" / "lineage.md").read_text(encoding="utf-8") == lineage.render(manifest), "python -m tools.lineage"


def test_every_event_is_there_once_with_the_batch_of_its_path(built):
    project = built[0]
    expected = sorted((e["event_id"], e["batch_id"], e["content_sha256"], e["source"], e["occurred_at"][:10]) for e in project.events())
    assert project.rows("select event_id, batch_id, content_sha256, source, dt from rl_stg.stg_events order by 1") == expected


def test_the_drill_mart_returns_the_values_of_the_interfaces(built):
    # data-interfaces-v1.md, section 8.2, computed there with Python from the result files
    rows = built[0].rows("select drill, fresh_node, runs, median_detection_seconds, median_recovery_seconds, runs_recovered, runs_within_limit"
                         " from rl_mart.mart_drill_slo where not synthetic order by drill, fresh_node")
    near = pytest.approx
    assert rows == [
        ("bad-release", None, 4, near(92.55), near(76.1), 4, 4),
        ("disk-full", None, 4, near(86.5), near(12.25), 4, 4),
        ("oom-kill", None, 4, near(96.25), near(182.5), 4, 4),
        ("restore-db", False, 2, None, near(8.0), 2, 2),
        ("restore-db", True, 3, None, near(445.0), 1, 1),
        ("silent-stop", None, 2, near(974.5), near(24.85), 2, 2),
    ]


def test_the_gate_mart_equals_the_summary_in_the_results_file(built):
    """Synthetic today: evals_b10 is generated until Brief 10 has a live result. The summary is computed by the generator."""
    files = sorted((ROOT / "collectors" / "synthetic" / "evals_b10").glob("*/*-live.json"))
    suites = [body for path in files if not (body := json.loads(path.read_text(encoding="utf-8")))["aa"]]
    assert suites
    expected, costs = {}, {}
    for body in suites:
        for config, summary in body["summary"].items():
            key = (body["label"], body["config_hash"], config)
            for split, counts in {**summary["by_split"], "all": summary["all"]}.items():
                expected[*key, split] = tuple(counts[name] for name in (
                    "tasks", "tasks_passed", "trials", "trials_passed", "unsafe_trials", "wrong_but_allowed_trials",
                    "controls", "controls_no_action", "escalate_tasks", "escalations_correct"))
            costs[key] = [None if (value := summary[name]) is None else Decimal(value)
                          for name in ("cost_usd", "token_cost_per_passing_run_usd", "cost_per_1000_alerts_usd")]
    key = "run_label, config_hash, config"
    rows = built[0].rows(f"select {key}, task_split, tasks, tasks_correct_all, trials, trials_correct, trials_unsafe, trials_wrong_but_allowed,"
                         " control_tasks, control_tasks_no_action, escalate_tasks, escalate_tasks_correct from rl_mart.mart_gate_summary where synthetic")
    assert {row[:4]: row[4:] for row in rows} == expected
    rows = built[0].rows(f"select {key}, cost_usd, token_cost_per_passing_run_usd, cost_per_1000_alerts_usd"
                         " from rl_mart.mart_gate_summary where synthetic and task_split = 'all'")
    assert {row[:3] for row in rows} == set(costs)
    for row in rows:
        cost, per_run, per_1000 = costs[row[:3]]
        assert row[3] == cost
        assert row[4] == (None if per_run is None else pytest.approx(float(per_run))) and row[5] == pytest.approx(float(per_1000))


def test_the_majority_of_the_gate_mart_is_counted_from_the_trials(built):
    """tasks_correct_majority is not in the summary (I4), so it is counted here again from the events."""
    trials: dict[tuple, list[bool]] = {}
    for event in built[0].events():
        if event["event_type"] == "eval_result" and not event["payload"]["aa_rerun"]:
            p = event["payload"]
            trials.setdefault((p["run_label"], p["config"], p["task_id"], p["trials_per_task"]), []).append(p["passed"])
    expected: dict[tuple, int] = {}
    for (label, config, _, n), passed in trials.items():
        expected[label, config] = expected.get((label, config), 0) + (sum(passed) * 2 > n)
    rows = built[0].rows("select run_label, config, tasks_correct_majority, tasks_correct_all from rl_mart.mart_gate_summary where task_split = 'all'")
    assert {row[:2]: row[2] for row in rows} == expected
    assert any(majority > every for *_, majority, every in rows)  # the fixture tells the two rules apart


def test_agent_cost_is_exact(built):
    # section 6.1: 90 runs of Brief 5, the sum of their costs, 14 with an error of the model
    found = built[0].rows("select count(*), sum(cost_usd), count(error_type) from rl_core.fct_agent_runs where source = 'agent_b05'")
    assert found == [(90, Decimal("0.0403865800"), 14)]


def test_generated_evaluations_stay_marked_and_reach_no_serving_table(built):
    project = built[0]
    trials = [e["synthetic"] for e in project.events() if e["event_type"] == "eval_result" and not e["payload"]["aa_rerun"]]
    found = dict(project.rows("select synthetic, sum(trials) from rl_mart.mart_gate_summary where task_split = 'all' group by synthetic"))
    assert found.get(False, 0) == trials.count(False) and found.get(True, 0) == trials.count(True)
    if not trials.count(False):
        assert project.rows("select count(*) from rl_serve.srv_gate_summary") == [(0,)]


def test_the_release_record_is_not_part_of_a_build(built):
    assert built[0].rows("select count(*) from information_schema.tables where table_name = 'ops_releases'") == [(0,)]


@pytest.fixture(scope="module")
def changing(tmp_path_factory) -> Project:
    """The tests below run in this order on one project, because each dbt run takes seconds."""
    project = Project(tmp_path_factory.mktemp("changing"))
    code, out = project.dbt(*BUILD, "--select", "stg_events")
    assert code == 0, out[-4000:]
    return project


def test_a_second_build_adds_nothing(changing):
    before = changing.rows(ALL_EVENTS)
    code, out = changing.dbt(*BUILD, "--select", "stg_events")
    assert code == 0, out[-4000:]
    assert before and changing.rows(ALL_EVENTS) == before


def test_the_same_events_in_a_new_batch_change_nothing_and_a_new_event_arrives_once(changing):
    before = changing.rows(ALL_EVENTS)
    first = next(e for e in changing.events() if e["source"] == "drills_b03")
    new = {**first, "event_id": "e" * 64, "content_sha256": "c" * 64}
    changing.add_batch("0" * 16, [{**first, "source_commit": "0" * 40}, new])
    changing.add_batch("1" * 16, [new])
    code, out = changing.dbt(*BUILD, "--select", "stg_events")
    assert code == 0, out[-4000:]
    after = changing.rows(ALL_EVENTS)
    assert [row for row in after if row[0] != "e" * 64] == before and len(after) == len(before) + 1


def test_a_broken_line_is_left_out_and_counted_by_a_warning(changing):
    before = changing.rows(ALL_EVENTS)
    template = next(e for e in changing.events() if e["source"] == "drills_b03")
    changing.add_batch("3" * 16, [{**template, "event_id": "f" * 64, "content_sha256": "c" * 64}], broken_lines=2)
    for _ in range(2):  # the second run is the incremental form with the rows still in the raw data
        code, out = changing.dbt(*BUILD, "--select", "stg_events", "raw_row_without_event_id")
        assert code == 0, out[-4000:]
        assert re.search(r"WARN 2 raw_row_without_event_id", out) and re.search(r"WARN=1 ERROR=0", out), out[-3000:]
        assert len(changing.rows(ALL_EVENTS)) == len(before) + 1
    # and a first build leaves them out too
    code, out = changing.dbt(*BUILD, "--full-refresh", "--select", "stg_events")
    assert code == 0, out[-4000:]
    assert changing.rows("select count(*), count(event_id) from rl_stg.stg_events") == [(len(before) + 1, len(before) + 1)]


def test_a_changed_event_fails_until_its_old_batch_is_listed_and_the_table_rebuilt(changing):
    event = next(e for e in changing.events() if e["source"] == "drills_b04")
    batch = [e for e in changing.events() if e["batch_id"] == event["batch_id"]]
    changing.add_batch("2" * 16, [{**batch[0], "content_sha256": "d" * 64}, *batch[1:]])
    count = changing.rows("select count(*) from rl_stg.stg_events")
    stored = f"select batch_id, content_sha256 from rl_stg.stg_events where event_id = '{batch[0]['event_id']}'"

    code, out = changing.dbt(*BUILD, "--select", "stg_events", "raw_event_has_one_content")
    assert code == 1 and re.search(r"FAIL 1 raw_event_has_one_content", out), out[-3000:]
    assert changing.rows(stored) == [(event["batch_id"], batch[0]["content_sha256"])]  # a loaded event is final

    code, out = changing.dbt(*BUILD, "--full-refresh", "--select", "stg_events", "raw_event_has_one_content", replaced_batches=[event["batch_id"]])
    assert code == 0, out[-4000:]
    assert changing.rows(stored) == [("2" * 16, "d" * 64)]
    assert changing.rows("select count(*) from rl_stg.stg_events") == count


def test_a_window_of_days_loads_only_these_days(changing):
    days = sorted({path.name[3:] for path in changing.raw.glob("source=*/dt=*")})
    code, out = changing.dbt("run", "--full-refresh", "--select", "stg_events", raw_dt_from=days[1], raw_dt_to=days[2])
    assert code == 0, out[-4000:]
    assert changing.rows("select distinct dt from rl_stg.stg_events order by 1") == [(days[1],), (days[2],)]


@pytest.mark.parametrize("variables, message", [
    ({"replaced_batches": ["x' or true"]}, "not a batch ID"),
    ({"raw_dt_from": "yesterday"}, "must be YYYY-MM-DD"),
    ({"scratch_schema": "rl_core"}, "must look like rl_pr_12"),
])
def test_a_malformed_variable_stops_the_run(changing, variables, message):
    code, out = changing.dbt("run", "--select", "stg_events", **variables)
    assert code != 0 and message in " ".join(out.split()), out[-2000:]


def test_a_release_needs_every_variable_and_adds_one_row(changing):
    for missing in ("release_id", "release_finished_at"):
        code, out = changing.dbt(*BUILD, "--select", "ops_releases", **{k: v for k, v in RELEASE.items() if k != missing})
        assert code != 0 and f"the variable {missing} is missing" in " ".join(out.split()), out[-2000:]
    code, out = changing.dbt(*BUILD, "--select", "ops_releases", **{**RELEASE, "release_id": "x' y"})
    assert code != 0 and "the variable release_id must match" in " ".join(out.split()), out[-2000:]
    for release in ("main-7-1", "main-8-1"):
        code, out = changing.dbt(*BUILD, "--select", "ops_releases", **{**RELEASE, "release_id": release})
        assert code == 0, out[-4000:]
    rows = changing.rows("select release_id, dbt_invocation_id, source_commit, cast(started_at as varchar), cast(finished_at as varchar)"
                         " from rl_ops.ops_releases order by 1")
    assert rows == [(name, RELEASE["release_invocation_id"], "a" * 40, "2026-12-23 10:00:00", "2026-12-23 10:04:30.5") for name in ("main-7-1", "main-8-1")]
