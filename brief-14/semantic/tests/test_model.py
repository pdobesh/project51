"""The semantic file loads, and a file that breaks a rule does not (PLAN.md A4)."""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path

import pytest
import yaml

from semantic import model as semantic_model
from semantic.model import SemanticError


def load_changed(tmp_path: Path, change) -> semantic_model.Model:
    raw = yaml.safe_load(semantic_model.PATH.read_text(encoding="utf-8"))
    change(raw)
    path = tmp_path / "rl_semantic.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return semantic_model.load(path)


def test_the_file_loads_with_the_five_serving_tables(model):
    assert {dataset.table for dataset in model.datasets.values()} == {
        "srv_gate_summary", "srv_drill_runs", "srv_ingest_lag", "srv_data_drills", "srv_tool_calls"}
    assert model.database == "rl_serve" and model.limits.max_rows == 50
    assert model.metric_names("internal") and set(model.metric_names()) == set(model.metric_names("public", "internal"))


def test_every_metric_has_a_meaning_a_unit_synonyms_and_three_sample_questions(model):
    for metric in model.metrics.values():
        assert metric.meaning.endswith(".") and metric.unit and metric.synonyms, metric.name
        assert len(metric.sample_questions) == 3, metric.name
    questions = [question for metric in model.metrics.values() for question in metric.sample_questions]
    assert len(set(questions)) == len(questions), "a sample question belongs to one metric"


def test_no_served_column_is_free_text_a_hash_or_a_path(model):
    """The brief: an agent sees no free text, no hash of evidence, no path. A string column is served only
    as a dimension with a closed list of values."""
    enumerated = {(d.dataset, d.column) for d in model.dimensions.values() if d.values is not None}
    for dataset in model.datasets.values():
        for column, kind in dataset.columns.items():
            assert not any(word in column for word in ("sha", "hash", "path", "key", "text", "message", "uri", "url")), column
            if kind == "string":
                assert (dataset.name, column) in enumerated, f"{dataset.name}.{column} is a string without allowed values"


def test_the_hash_ignores_line_endings_and_follows_the_content(tmp_path):
    text = semantic_model.PATH.read_bytes().replace(b"\r\n", b"\n")
    unix, windows, other = tmp_path / "a.yaml", tmp_path / "b.yaml", tmp_path / "c.yaml"
    unix.write_bytes(text)
    windows.write_bytes(text.replace(b"\n", b"\r\n"))
    other.write_bytes(text + b"# changed\n")
    assert semantic_model.sha256(unix) == semantic_model.sha256(windows) == hashlib.sha256(text).hexdigest()
    assert semantic_model.sha256(other) != semantic_model.sha256(unix)
    assert semantic_model.load().sha256 == semantic_model.sha256(unix)


def test_describe_shows_public_metrics_only_when_asked(model):
    public = semantic_model.describe(model, "public")
    names = {metric["name"] for metric in public["metrics"]}
    assert names == set(model.metric_names("public")) and not names & set(model.metric_names("internal"))
    assert public["limits"]["max_rows"] == 50
    assert {d["name"] for d in public["dimensions"]} <= set(model.dimensions)
    everything = semantic_model.describe(model)
    assert {metric["name"] for metric in everything["metrics"]} == set(model.metrics)


def _set(path: list, value):
    def change(raw):
        node = raw
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value
    return change


def _drop(path: list):
    def change(raw):
        node = raw
        for key in path[:-1]:
            node = node[key]
        del node[path[-1]]
    return change


BROKEN = {
    "a function call in an expression": _set(["metrics", "median_detection_seconds", "expression"], "abs(detection_seconds)"),
    "a subquery in a where": _set(["metrics", "drill_runs", "where"], "drill IN (SELECT drill FROM srv_drill_runs)"),
    "two statements in a where": _set(["metrics", "tool_calls", "where"], "NOT synthetic; DROP TABLE x"),
    "a column of another dataset": _set(["metrics", "drill_runs", "where"], "late"),
    "a column with a table name": _set(["metrics", "tool_calls", "where"], "srv_tool_calls.synthetic"),
    "a star as an expression": _set(["metrics", "tasks_evaluated", "expression"], "*"),
    "a dimension of another dataset": _set(["metrics", "drill_runs", "dimensions"], ["config"]),
    "a dimension that does not exist": _set(["metrics", "drill_runs", "dimensions"], ["node"]),
    "a time grain as a filter": _set(["metrics", "drill_runs", "filters"], ["week"]),
    "a dataset that does not exist": _set(["metrics", "drill_runs", "dataset"], "core_runs"),
    "a table outside the serving layer": _set(["datasets", "drill_runs", "table"], "fct_drill_runs"),
    "a time column that is not a date": _set(["datasets", "drill_runs", "time_column"], "drill"),
    "two sample questions": _set(["metrics", "drill_runs", "sample_questions"], ["How many drills ran?", "How many drills were run?"]),
    "a count with an expression": _set(["metrics", "drill_runs", "expression"], "detection_limit_seconds"),
    "a ratio without a denominator": _drop(["metrics", "cost_per_correct_task", "denominator"]),
    "a sum without an expression": _drop(["metrics", "tasks_evaluated", "expression"]),
    "max_rows above 50": _set(["limits", "max_rows"], 5000),
    "an allowed value with a quote": _set(["dimensions", "drill", "values"], ["pod'oom"]),
    "a string dimension without values": _drop(["dimensions", "drill", "values"]),
    "a boolean dimension on a string column": _set(["dimensions", "within_limit", "column"], "drill"),
    "requires a dimension that cannot be a filter": _set(["metrics", "median_recovery_seconds", "requires"], ["week"]),
    "requires a dimension the metric does not have": _set(["metrics", "eval_cost_usd", "requires"], ["drill"]),
    "an empty requires": _set(["metrics", "eval_cost_usd", "requires"], []),
    "an unknown key": _set(["metrics", "drill_runs", "order_by"], "1"),
    "no public metric": lambda raw: [body.update(visibility="internal") for body in raw["metrics"].values()],
}


@pytest.mark.parametrize("name", sorted(BROKEN))
def test_a_file_that_breaks_a_rule_does_not_load(tmp_path, name):
    with pytest.raises(SemanticError):
        load_changed(tmp_path, BROKEN[name])


def test_the_unchanged_copy_loads(tmp_path):
    """The helper itself: a copy without a change is valid, so the failures above come from the change."""
    assert load_changed(tmp_path, lambda raw: copy.deepcopy(raw)).metrics.keys() == semantic_model.load().metrics.keys()
