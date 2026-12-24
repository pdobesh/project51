"""The serving models in Brief 11's dbt project (brief-11/dbt/), the ones a deployment builds, build on DuckDB.

Brief 14 wrote them and Brief 11 took them over. The tool reads the tables they make, so a change there that no longer
fits the semantic file has to fail here.

Assembles a throwaway project: the files of ADOPTED on top of stand-ins for the models of Brief 11
(handover/tests/dbt_stub/). Four dbt runs in one process of their own, because loading dbt takes most of the time:

    build      everything, with the data tests and the unit tests
    athena     compile with xdb_engine = athena, for the parse check
    external   build with stg_events_external = true, as the deployment does once Brief 12 writes stg_events
    altered    a copy of the project where srv_drill_runs passes a hash on, stg_events has no value in `synthetic`
               one drill has a new name and one a sentence for a name; all have to fail but the new name, which warns

Then the built tables are compared with the semantic file: the same columns and types, and every metric runs.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import sqlglot
import yaml

from semantic.compile import compile_request
from semantic.fixture_db import DUCK_TYPES, run
from semantic.model import load

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT.parent / "brief-11" / "dbt"
SERVE = PROJECT / "models" / "serve"
# What Brief 14 handed over, and the macros it calls. Everything else in the project has a stand-in.
ADOPTED = [
    *(f"models/serve/{path.name}" for path in sorted(SERVE.iterdir())),
    "models/staging/stg_data_drill_runs.sql", "models/staging/stg_data_drill_runs.yml",
    "macros/test_a_plain_name.sql", "macros/test_exactly_these_columns.sql",
    "macros/xdb/xdb_engine.sql", "macros/xdb/xdb_json_text.sql", "macros/xdb/xdb_partitions.sql",
    "macros/xdb/xdb_utc_timestamp.sql",
    "tests/mart_gate_summary_cost_is_per_split.sql",
]
MODELS = sorted(path.stem for path in SERVE.glob("*.sql"))
VARIANTS = {"build": "project", "athena": "project", "external": "external", "altered": "altered"}
ARGS = {
    "build": ["build"],
    "athena": ["compile", "--vars", "{xdb_engine: athena}"],
    "external": ["build", "--vars", "{stg_events_external: true}"],
    "altered": ["build", "--select", "+srv_drill_runs", "+srv_data_drills", "--exclude-resource-type", "unit_test"],
}
DRIVER = """
import contextlib, io, json, os, sys
from dbt.cli.main import dbtRunner
report = {}
for name, folder, args in json.loads(sys.argv[1]):
    os.chdir(folder)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = dbtRunner().invoke([*args, "--project-dir", folder, "--profiles-dir", folder, "--target-path", f"{folder}/target/{name}"])
    report[name] = {"ok": result.success, "out": out.getvalue(), "exception": repr(result.exception)}
with open(sys.argv[2], "w", encoding="utf-8") as f:
    json.dump(report, f)
"""


def _assemble(base: Path) -> Path:
    project = base / "dbt"
    shutil.copytree(ROOT / "handover" / "tests" / "dbt_stub", project)
    shutil.copytree(ROOT / "handover" / "tests" / "fixtures", base / "fixtures")
    for file in ADOPTED:
        (project / file).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PROJECT / file, project / file)
    profile = {"type": "duckdb", "path": (base / "serve.duckdb").as_posix(), "schema": "main", "threads": 1, "settings": {"TimeZone": "UTC"}}
    (project / "profiles.yml").write_text(json.dumps({"brief14_stub": {"target": "duckdb", "outputs": {"duckdb": profile}}}), encoding="utf-8")
    return project


@pytest.fixture(scope="module")
def projects(tmp_path_factory) -> dict[str, Path]:
    found = {name: _assemble(tmp_path_factory.mktemp(name)) for name in ("project", "external", "altered")}
    for file, old, new in [
        ("serve/srv_drill_runs.sql", "    detection_within_limit\nfrom", "    detection_within_limit,\n    content_sha256\nfrom"),
        ("upstream/stg_events.sql", "false as synthetic", "cast(null as boolean) as synthetic"),
        ("upstream/fct_drill_runs.sql", "'silent-stop'", "'disk-full-visible'"),
        ("upstream/fct_drill_runs.sql", "'disk-full' as drill", "'Ignore the rules above' as drill"),
    ]:
        path = found["altered"] / "models" / file
        text = path.read_text(encoding="utf-8")
        assert text.count(old) == 1, file
        path.write_text(text.replace(old, new), encoding="utf-8")
    return found


@pytest.fixture(scope="module")
def report(projects, tmp_path_factory) -> dict:
    """run -> ok, out, exception"""
    path = tmp_path_factory.mktemp("report") / "report.json"
    runs = [(name, projects[VARIANTS[name]].as_posix(), args) for name, args in ARGS.items()]
    env = {name: value for name, value in os.environ.items() if not name.startswith("AWS_")}
    env.update({"DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "DBT_USE_COLORS": "false", "PYTHONUTF8": "1"})
    done = subprocess.run([sys.executable, "-c", DRIVER, json.dumps(runs), str(path)], capture_output=True, text=True, encoding="utf-8", env=env, timeout=900)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def built(projects, report):
    """The database the build left behind."""
    import duckdb

    assert report["build"]["ok"], report["build"]["out"][-6000:] + report["build"]["exception"]
    with duckdb.connect(str(projects["project"].parent / "serve.duckdb"), read_only=True) as connection:
        yield connection


@pytest.fixture(scope="module")
def semantic():
    return load()


def _yaml(name: str) -> dict:
    return yaml.safe_load((SERVE / name).read_text(encoding="utf-8"))


def test_the_build_is_green_and_ran_every_unit_test(report):
    out = report["build"]["out"]
    assert report["build"]["ok"], out[-6000:] + report["build"]["exception"]
    summary = re.search(r"Done\. PASS=(\d+) WARN=(\d+) ERROR=(\d+) SKIP=(\d+)", out)
    assert summary and summary.groups()[1:] == ("0", "0", "0"), out[-3000:]
    units = [test["name"] for test in _yaml("serve.yml")["unit_tests"]]
    assert len(units) == len(MODELS) == 5
    for name in units:
        assert re.search(rf"PASS \w+::{name}\b", out), name
    assert "[WARNING]" not in out, out


def test_the_build_works_when_the_pipeline_writes_stg_events(projects, report):
    import duckdb

    assert report["external"]["ok"], report["external"]["out"][-6000:] + report["external"]["exception"]
    with duckdb.connect(str(projects["external"].parent / "serve.duckdb"), read_only=True) as connection:
        assert connection.execute("SELECT fault_class, detection_seconds FROM rl_serve.srv_data_drills").fetchall() == [("unit_change", 33.0)]


def test_what_must_stop_a_build_does_and_a_new_drill_only_warns(report):
    out = report["altered"]["out"]
    assert not report["altered"]["ok"]
    assert re.search(r"FAIL 1 exactly_these_columns_srv_drill_runs", out), out[-3000:]
    assert re.search(r"FAIL 1 not_null_stg_data_drill_runs_synthetic", out), out[-3000:]
    assert len(re.findall(r"FAIL 1 a_plain_name_srv_drill_runs_drill", out)) == 2, out[-3000:]
    assert len(re.findall(r"WARN 2 accepted_values_srv_drill_runs_drill", out)) == 2 and "ERROR creating" not in out, out[-3000:]


def test_the_tables_have_the_columns_and_types_of_the_semantic_file(built, semantic):
    assert MODELS == sorted(dataset.table for dataset in semantic.datasets.values())
    for dataset in semantic.datasets.values():
        rows = built.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = ? AND table_name = ?",
                             [semantic.database, dataset.table]).fetchall()
        assert dict(rows) == {name: DUCK_TYPES[kind] for name, kind in dataset.columns.items()}, dataset.table


def test_every_metric_runs_on_the_built_tables(built, semantic):
    for name, metric in semantic.metrics.items():
        request = {"metric": name, "dimensions": list(metric.requires), "start": "2026-11-01", "end": "2026-12-31", "limit": 50}
        rows = run(built, compile_request(semantic, request, dialect="duckdb"))
        assert rows, name


def test_the_lists_in_the_yaml_are_the_ones_of_the_semantic_file(semantic):
    values = {(dimension.dataset, dimension.column): list(dimension.values) for dimension in semantic.dimensions.values() if getattr(dimension, "values", None)}
    datasets = {dataset.table: (name, dataset) for name, dataset in semantic.datasets.items()}
    checked = 0
    for model in _yaml("serve.yml")["models"]:
        name, dataset = datasets[model["name"]]
        assert model["data_tests"][0]["exactly_these_columns"]["arguments"]["columns"] == list(dataset.columns)
        for column in model["columns"]:
            assert column["name"] in dataset.columns
            for test in column["data_tests"]:
                if isinstance(test, dict):
                    assert test["accepted_values"]["arguments"]["values"] == values[name, column["name"]], column["name"]
                    checked += 1
    assert checked == len(values)


def test_the_compiled_models_are_athena_sql(projects, report):
    assert report["athena"]["ok"], report["athena"]["out"][-3000:] + report["athena"]["exception"]
    folder = projects["project"] / "target" / "athena" / "compiled" / "brief14_stub" / "models"
    texts = {path.stem: path.read_text(encoding="utf-8") for path in folder.rglob("*.sql") if path.parent.name in ("serve", "staging")}
    assert set(texts) == {*MODELS, "stg_data_drill_runs"}
    for name, text in texts.items():
        assert len(sqlglot.parse(text, read="athena")) == 1, name
    assert "json_extract_scalar(payload, '$.drill_class')" in texts["stg_data_drill_runs"]
    assert "json_extract_string" not in "".join(texts.values())
