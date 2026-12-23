"""The change feed of dim_drill (handover/brief-11/change-feed/): change data capture, micro-batch.

Two levels, because a dbt run is slow:
- one process runs dbt-duckdb in a throwaway project: a build after each delivered batch, a build of
  all batches at once into another database, and the compile runs. It proves the materializations and
  the snapshot.
- the case tests take the SQL that dbt compiled and run it on an in-memory DuckDB with their own
  deliveries. Only the final insert into the log is done by the test instead of dbt's merge.
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import sqlglot

from tools import build_change_feed

ROOT = Path(__file__).resolve().parents[1]
FEED = ROOT / "handover" / "brief-11" / "change-feed"
pytest.importorskip("dbt.version", reason="dbt-core not installed")
import duckdb  # noqa: E402

BATCHES = list(build_change_feed.build(12).items())
MODELS = ("stg_dim_drill_change_log", "dim_drill", "dim_drill_feed_problems", "dim_drill_history")
DUMPED = ("dim_drill", "snap_dim_drill", "dim_drill_history", "dim_drill_feed_problems", "stg_dim_drill_change_log")

DRIVER = """
import contextlib, io, json, shutil, sys
from pathlib import Path
from dbt.cli.main import dbtRunner
base = Path(sys.argv[1])
proj, landed, batches, report = base / "dbt", base / "fixtures/change_feed/dim_drill_changes", json.loads(sys.argv[2]), {}

def run(name, *args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = dbtRunner().invoke([*args, "--project-dir", str(proj)])
    for dump in proj.glob("dump_*.json"):
        dump.replace(base / f"{name}.{dump.name}")
    if (proj / "target/compiled").exists():
        shutil.copytree(proj / "target/compiled", base / "compiled" / name)
        shutil.rmtree(proj / "target/compiled")
    report[name] = {"ok": result.success, "out": out.getvalue(), "exception": repr(result.exception)}

for number, batch in enumerate(batches, start=1):
    shutil.copytree(base / "delivery" / batch, landed / batch)
    if number == 1:
        run("first", "compile")
    run(f"step{number}", "build")
run("again", "build", "--full-refresh")
run("next", "compile")
run("once", "build", "--target", "once")
run("athena", "compile", "--vars", "{xdb_engine: athena, change_feed_ignored_batches: [0123456789abcdef]}")
(base / "report.json").write_text(json.dumps(report), encoding="utf-8")
"""


@pytest.fixture(scope="module")
def base(tmp_path_factory) -> Path:
    """The folder of the finished dbt runs: report.json, compiled/<run>/, <run>.dump_<table>.json."""
    base = tmp_path_factory.mktemp("change_feed")
    proj = base / "dbt"
    shutil.copytree(FEED / "dbt", proj)
    shutil.copytree(FEED / "fixtures" / "change_feed" / "dim_drill_changes", base / "delivery")
    dumps = "\n".join(f"  - \"copy (select * from {{{{ target.schema }}}}.{t}) to 'dump_{t}.json' (format json, array true)\"" for t in DUMPED)
    (proj / "dbt_project.yml").write_text(f"""
name: brief11_stub
version: '0.0.1'
profile: brief11_stub
model-paths: [models]
macro-paths: [macros]
snapshot-paths: [snapshots]
test-paths: [tests]
models:
  +table_type: iceberg
snapshots:
  +table_type: iceberg
on-run-end:
{dumps}
""", encoding="utf-8")
    outputs = "".join(f"""
    {name}:
      type: duckdb
      path: {(base / (name + '.duckdb')).as_posix()}
      settings: {{TimeZone: UTC}}""" for name in ("steps", "once"))
    (proj / "profiles.yml").write_text(f"brief11_stub:\n  target: steps\n  outputs:{outputs}\n", encoding="utf-8")

    env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
    env.update({"DBT_PROFILES_DIR": str(proj), "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "DBT_USE_COLORS": "false"})
    done = subprocess.run([sys.executable, "-c", DRIVER, base.as_posix(), json.dumps([f"batch={b}" for b, _ in BATCHES])],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, cwd=proj, timeout=1500)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    return base


@pytest.fixture(scope="module")
def report(base) -> dict:
    return json.loads((base / "report.json").read_text(encoding="utf-8"))


def dump(base: Path, run: str, table: str) -> list[dict]:
    rows = json.loads((base / f"{run}.dump_{table}.json").read_text(encoding="utf-8"))
    return sorted(rows, key=lambda r: json.dumps(r, sort_keys=True))


def compiled(base: Path, run: str, model: str) -> str:
    hits = [p for p in (base / "compiled" / run).rglob(f"{model}.sql")]
    assert len(hits) == 1, hits
    return hits[0].read_text(encoding="utf-8")


def ok(report: dict, *runs: str) -> None:
    for run in runs:
        assert report[run]["ok"], run + report[run]["out"][-5000:] + report[run]["exception"]


# --- the fixtures ---------------------------------------------------------------------------

def test_fixtures_are_what_the_generator_writes():
    assert build_change_feed.differences(build_change_feed.build(12)) == []
    assert build_change_feed.build(12) == build_change_feed.build(12) != build_change_feed.build(13)


def test_fixtures_are_synthetic_and_carry_their_batch_id():
    for batch_id, text in BATCHES:
        assert re.fullmatch(r"[0-9a-f]{16}", batch_id)
        for row in map(json.loads, text.splitlines()):
            assert row["synthetic"] is True and row["batch_id"] == batch_id


# --- dbt: batch by batch ----------------------------------------------------------------------

def applied(base: Path, run: str) -> list[int]:
    return sorted(r["change_seq"] for r in dump(base, run, "stg_dim_drill_change_log"))


def test_every_build_applies_up_to_the_first_hole(base, report):
    ok(report, "first", "step1", "step3", "step4", "step5", "step6")
    assert [len(applied(base, f"step{n}")) for n in range(1, 7)] == [4, 5, 9, 11, 11, 13]
    for n in range(1, 7):
        assert applied(base, f"step{n}") == list(range(1, len(applied(base, f"step{n}")) + 1))


def test_a_gap_fails_the_run_but_not_the_dimension(base, report):
    """The second batch leaves out change 6: the run is red, and what is built is the state after 5."""
    assert not report["step2"]["ok"]
    assert re.search(r"Done\. PASS=\d+ WARN=0 ERROR=1 SKIP=0", report["step2"]["out"]), report["step2"]["out"][-3000:]
    assert "dim_drill_feed_has_no_error" in report["step2"]["out"]
    assert dump(base, "step2", "dim_drill_feed_problems") == [
        {"problem": "gap", "severity": "error", "first_change_seq": 6, "last_change_seq": 6, "drill": None}]
    assert {r["drill"]: r["change_seq"] for r in dump(base, "step2", "dim_drill")} == {
        "bad-release": 1, "oom-kill": 3, "disk-full": 4, "restore-db": 5}
    assert dump(base, "step3", "dim_drill_feed_problems") == []


def test_micro_batches_and_all_at_once_give_the_same_current_state(base, report):
    ok(report, "step6", "once")
    assert dump(base, "step6", "dim_drill") == dump(base, "once", "dim_drill")
    assert {r["drill"]: r["change_seq"] for r in dump(base, "once", "dim_drill")} == {
        "disk-full": 4, "oom-kill": 8, "bad-release": 9, "restore-db": 12}


def test_the_same_batch_again_and_a_full_refresh_change_nothing(base, report):
    ok(report, "step5", "again")
    for table in ("dim_drill", "snap_dim_drill", "stg_dim_drill_change_log"):
        assert dump(base, "step5", table) == dump(base, "step4", table), table
        assert dump(base, "again", table) == dump(base, "step6", table), table


# --- dbt: the snapshot ------------------------------------------------------------------------

def changed_at(seq: int) -> str:
    for _, text in BATCHES:
        for row in map(json.loads, text.splitlines()):
            if row["change_seq"] == seq:
                return row["changed_at"]
    raise KeyError(seq)


def versions(rows: list[dict], start: str, end: str) -> dict:
    """(drill, change number) -> the numbers of the changes at which the version begins and ends."""
    by_time = {changed_at(n)[:23].replace("T", " "): n for n in range(1, 14)}
    def number(value):
        if value is None:
            return None
        text = value.replace("T", " ")
        text = text if "." in text else text + ".000"
        return by_time[text.ljust(23, "0")[:23]]
    return {(r["drill"], r["change_seq"]): (number(r[start]), number(r[end])) for r in rows}


def test_the_snapshot_closes_a_deleted_row_at_the_time_of_the_delete(base, report):
    ok(report, "step4")
    snap = dump(base, "step4", "snap_dim_drill")
    assert versions([r for r in snap if r["drill"] == "restore-db"], "dbt_valid_from", "dbt_valid_to") == {
        ("restore-db", 5): (5, 10), ("restore-db", 10): (10, None)}
    history = dump(base, "step4", "dim_drill_history")
    assert versions([r for r in history if r["drill"] == "restore-db"], "valid_from", "valid_to") == {("restore-db", 5): (5, 10)}


def test_history_after_all_batches(base, report):
    ok(report, "step6")
    assert versions(dump(base, "step6", "dim_drill_history"), "valid_from", "valid_to") == {
        # 2 (disk-full before the update in the same batch) was never seen by a run
        ("disk-full", 4): (4, None),
        ("oom-kill", 3): (3, 8),            # 6 not seen: 3 looks valid until 8, in truth until 6
        ("oom-kill", 8): (8, None),
        ("bad-release", 1): (1, 9),         # delete 7 not seen: looks unbroken
        ("bad-release", 9): (9, None),
        ("restore-db", 5): (5, 10),         # the delete was seen: closed, with a break until 12
        ("restore-db", 12): (12, None),
        ("silent-stop", 11): (11, 13),      # deleted for good: only a closed row
    }


def test_the_snapshot_depends_on_the_runs_and_the_log_does_not(base, report):
    """One run over everything keeps one version per drill; the change log still has all of them."""
    ok(report, "once")
    assert versions(dump(base, "once", "dim_drill_history"), "valid_from", "valid_to") == {
        ("disk-full", 4): (4, None), ("oom-kill", 8): (8, None), ("bad-release", 9): (9, None), ("restore-db", 12): (12, None)}
    def log(run):
        return [{k: v for k, v in r.items() if k != "batch_id"} for r in dump(base, run, "stg_dim_drill_change_log")]
    key = lambda r: r["change_seq"]  # noqa: E731
    assert sorted(log("once"), key=key) == sorted(log("step6"), key=key)


# --- cases on the compiled SQL -----------------------------------------------------------------

class Feed:
    """The compiled models on an in-memory DuckDB. deliver() lands a batch, run() is one micro-batch run."""

    def __init__(self, sql: dict[str, str]):
        self.sql, self.con, self.batches = sql, duckdb.connect(), 0
        self.con.execute("set TimeZone = 'UTC'")
        self.con.execute("""create table feed (change_seq bigint, op varchar, changed_at varchar, drill varchar, source_repo varchar,
            detection_from varchar, detection_limit_seconds bigint, recovery_from varchar, recovery_limit_seconds bigint,
            synthetic boolean, batch_id varchar)""")
        self.has_log = False

    def deliver(self, changes: list[dict]) -> "Feed":
        self.batches += 1
        for c in changes:
            row = {**c, "batch_id": f"{self.batches:016x}"}
            self.con.execute("insert into feed by name select " + ", ".join(f"? as {k}" for k in row), list(row.values()))
        return self

    def run(self) -> "Feed":
        if self.has_log:
            self.con.execute("insert into stg_dim_drill_change_log by name " + self.sql["next"])
        else:
            self.con.execute("create table stg_dim_drill_change_log as " + self.sql["first"])
            self.has_log = True
        for model in ("dim_drill", "dim_drill_feed_problems"):
            self.con.execute(f"create or replace table {model} as " + self.sql[model])
        return self

    def state(self) -> dict[str, tuple]:
        rows = self.con.execute("select drill, change_seq, recovery_limit_seconds from dim_drill").fetchall()
        assert len({r[0] for r in rows}) == len(rows)
        return {r[0]: r[1:] for r in rows}

    def log(self) -> list[int]:
        return [r[0] for r in self.con.execute("select change_seq from stg_dim_drill_change_log order by 1").fetchall()]

    def problems(self) -> list[tuple]:
        return self.con.execute("""select problem, severity, first_change_seq, last_change_seq from dim_drill_feed_problems
                                   order by first_change_seq nulls first, problem""").fetchall()


@pytest.fixture(scope="module")
def sql(base, report) -> dict[str, str]:
    ok(report, "first", "next")
    def text(run, model):
        out = re.sub(r"read_ndjson\(.*?\}\)", "feed", compiled(base, run, model), flags=re.S)
        out = re.sub(r'"(?:steps|once)"\."main"\.', "", out)
        assert "read_ndjson" not in out and '"main"' not in out
        return out
    return {"first": text("first", "stg_dim_drill_change_log"), "next": text("next", "stg_dim_drill_change_log"),
            "dim_drill": text("next", "dim_drill"), "dim_drill_feed_problems": text("next", "dim_drill_feed_problems")}


@pytest.fixture
def feed(sql):
    feeds = []
    def new() -> Feed:
        feeds.append(Feed(sql))
        return feeds[-1]
    yield new
    for f in feeds:
        f.con.close()


def change(seq, op, drill, limit=60, minute=None, **more) -> dict:
    minute = seq if minute is None else minute
    row = {"change_seq": seq, "op": op, "changed_at": f"2026-12-01T{minute // 60:02d}:{minute % 60:02d}:00.000Z", "drill": drill,
           "synthetic": True}
    if op != "delete":
        row |= {"source_repo": "example/drills", "recovery_from": "mitigated", "recovery_limit_seconds": limit}
    return row | more


def test_changes_out_of_order(feed):
    f = feed().deliver([change(3, "update", "a", 90), change(1, "insert", "a", 30), change(2, "update", "a", 60)]).run()
    assert f.state() == {"a": (3, 90)} and f.problems() == []


def test_a_late_change_does_not_overwrite_a_newer_one(feed):
    f = feed().deliver([change(1, "insert", "a", 30), change(3, "update", "a", 90)]).run()
    assert f.state() == {"a": (1, 30)}
    f.deliver([change(2, "update", "a", 60)]).run()
    assert f.state() == {"a": (3, 90)} and f.problems() == []


def test_the_same_change_twice_in_one_batch_and_in_a_later_one(feed):
    one = change(1, "insert", "a", 30)
    f = feed().deliver([one, one]).run().deliver([one, change(2, "update", "a", 60)]).run()
    assert f.log() == [1, 2] and f.state() == {"a": (2, 60)} and f.problems() == []


def test_the_same_batch_twice_before_and_after_a_run(feed):
    batch = [change(1, "insert", "a", 30), change(2, "insert", "b"), change(3, "delete", "a")]
    f = feed().deliver(batch).deliver(batch).run()
    before = f.state()
    f.deliver(batch).run().run()
    assert f.state() == before == {"b": (2, 60)} and f.log() == [1, 2, 3] and f.problems() == []


def test_several_changes_of_one_key_in_one_batch_with_delete_and_new_insert(feed):
    f = feed().deliver([change(1, "insert", "a", 30), change(2, "update", "a", 60), change(3, "delete", "a"),
                        change(4, "insert", "a", 120)]).run()
    assert f.state() == {"a": (4, 120)} and f.problems() == []


def test_operations_that_do_not_fit_are_applied_and_reported(feed):
    f = feed().deliver([change(1, "update", "a", 30), change(2, "insert", "a", 60), change(3, "delete", "b"),
                        change(4, "delete", "a"), change(5, "update", "a", 90)]).run()
    assert f.state() == {"a": (5, 90)}
    assert f.problems() == [("update_of_unknown_key", "warn", 1, 1), ("insert_of_existing_key", "warn", 2, 2),
                            ("delete_of_unknown_key", "warn", 3, 3), ("update_of_unknown_key", "warn", 5, 5)]


def test_gaps_hold_the_feed_and_are_all_listed(feed):
    f = feed().deliver([change(n, "insert", f"d{n}") for n in (3, 4, 8)]).run()
    assert f.state() == {} and f.problems() == [("gap", "error", 1, 2), ("gap", "error", 5, 7)]
    f.deliver([change(n, "insert", f"d{n}") for n in (1, 2)]).run()
    assert f.log() == [1, 2, 3, 4] and f.problems() == [("gap", "error", 5, 7)]


def test_a_missing_last_change_cannot_be_seen(feed):
    """The documented limit: the feed does not say how far it should go."""
    assert feed().deliver([change(1, "insert", "a")]).run().problems() == []


def test_two_contents_for_one_number_hold_the_feed(feed):
    f = feed().deliver([change(1, "insert", "a", 30), change(2, "update", "a", 60)]).deliver([change(2, "update", "a", 61)]).run()
    assert f.state() == {"a": (1, 30)} and f.problems() == [("conflicting_content", "error", 2, 2)]


def test_another_content_for_an_applied_number_is_reported_and_not_applied(feed):
    f = feed().deliver([change(1, "insert", "a", 30), change(2, "update", "a", 60)]).run()
    f.deliver([change(1, "insert", "a", 31), change(3, "insert", "b")]).run()
    assert f.state() == {"a": (2, 60), "b": (3, 60)}
    assert f.problems() == [("conflicting_content", "error", 1, 1)]


@pytest.mark.parametrize("bad", [
    {"op": "upsert"}, {"op": None}, {"drill": None}, {"changed_at": "yesterday"}, {"changed_at": None},
    {"recovery_limit_seconds": None}, {"synthetic": None}], ids=str)
def test_an_invalid_record_holds_the_feed(feed, bad):
    f = feed().deliver([change(1, "insert", "a", 30), change(2, "update", "a", 60) | bad, change(3, "insert", "b")]).run()
    assert f.state() == {"a": (1, 30)} and f.problems() == [("invalid_record", "error", 2, 2)]


def test_a_record_without_a_usable_number_is_reported(feed):
    f = feed().deliver([change(1, "insert", "a"), change(2, "insert", "b") | {"change_seq": None},
                        change(3, "insert", "c") | {"change_seq": 0}]).run()
    assert f.log() == [1]
    assert f.problems() == [("invalid_record", "error", None, None), ("invalid_record", "error", 0, 0)]


@pytest.mark.parametrize("minute", [1, 0], ids=["same time", "earlier"])
@pytest.mark.parametrize("runs", [1, 2])
def test_a_time_that_is_not_later_holds_the_feed(feed, minute, runs):
    f = feed().deliver([change(1, "insert", "a", 30)])
    if runs == 2:
        f.run()
    f.deliver([change(2, "update", "a", 60, minute=minute)]).run()
    assert f.state() == {"a": (1, 30)} and f.problems() == [("time_not_later", "error", 2, 2)]
    # the times of two different drills need no order
    g = feed().deliver([change(1, "insert", "a", 30), change(2, "insert", "b", 60, minute=minute)]).run()
    assert g.log() == [1, 2] and g.problems() == []


def random_changes(rng: random.Random, n: int) -> list[dict]:
    return [change(seq, rng.choice(["insert", "update", "update", "delete"]), rng.choice("abc"), rng.randrange(1000))
            for seq in range(1, n + 1)]


def expected_state(changes: list[dict], delivered: set[int]) -> tuple[list[int], dict]:
    """The reference in plain Python: one change after the other, up to the first missing number."""
    state, done = {}, []
    for c in changes:
        if c["change_seq"] not in delivered:
            break
        done.append(c["change_seq"])
        if c["op"] == "delete":
            state.pop(c["drill"], None)
        else:
            state[c["drill"]] = (c["change_seq"], c["recovery_limit_seconds"])
    return done, state


@pytest.mark.parametrize("seed", range(25))
def test_any_split_into_batches_gives_the_state_of_the_reference(feed, seed):
    rng = random.Random(seed)
    changes = random_changes(rng, 14)
    order = changes + rng.sample(changes, 5)        # five changes come twice
    rng.shuffle(order)
    f, delivered = feed(), set()
    while order:
        size = rng.randint(1, 6)
        batch, order = order[:size], order[size:]
        delivered |= {c["change_seq"] for c in batch}
        f.deliver(batch).run()
        assert (f.log(), f.state()) == expected_state(changes, delivered)
        assert any(p[0] == "gap" for p in f.problems()) == (max(delivered) != len(delivered))
    assert f.state() == feed().deliver(changes).run().state()


# --- the SQL for Athena ------------------------------------------------------------------------

def test_athena_sql_parses_as_trino(base, report):
    ok(report, "athena")
    for model in MODELS:
        text = compiled(base, "athena", model)
        assert "try_cast" not in text
        parsed = sqlglot.parse(re.sub(r"read_ndjson\(.*?\}\)", '"rl_raw"."dim_drill_changes"', text, flags=re.S), read="trino")
        assert len(parsed) == 1
    log = compiled(base, "athena", "stg_dim_drill_change_log")
    assert "cast(try(from_iso8601_timestamp(changed_at)) at time zone 'UTC' as timestamp(6))" in log
    assert "not in ('0123456789abcdef')" in log                          # the list of ignored batches
    assert '"main"."stg_dim_drill_change_log"' in log                    # the branch of a second run


def test_no_engine_specific_sql_outside_the_xdb_macros():
    for path in (FEED / "dbt").rglob("*.sql"):
        if "xdb" not in path.parts:
            text = re.sub(r"\{#.*?#\}", "", path.read_text(encoding="utf-8"), flags=re.S).lower()
            for word in ("qualify", "read_ndjson", "try_cast", "::", "from_iso8601", "quantile_cont", "exclude (", "target.type"):
                assert word not in text, f"{path.name}: {word}"


def test_the_feed_does_not_start_the_ingestion_pipeline():
    """Its objects are outside incoming/, the only prefix of the EventBridge rule."""
    readme = (FEED / "README.md").read_text(encoding="utf-8")
    assert "change-feed/dim_drill_changes/batch=<batch_id>/changes.ndjson" in readme
    limits = (ROOT / "checks" / "limits.yaml").read_text(encoding="utf-8")
    assert re.search(r'^landing_key_pattern: "incoming/', limits, flags=re.M)
