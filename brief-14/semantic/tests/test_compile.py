"""The compiler (PLAN.md A5): the SQL parses in the Athena dialect, the same request runs on DuckDB against
the fixtures and gives the number an independent reading of the rows gives, and the rejected requests stay
rejected. No AWS, no network."""

from __future__ import annotations

import copy
import csv
import datetime as dt
import re
import statistics
from pathlib import Path

import pytest
import sqlglot
import yaml
from sqlglot import exp

from semantic import compile as compiler
from semantic import fixture_db
from semantic.compile import Rejected, compile_request

REJECTIONS = yaml.safe_load(Path(__file__).with_name("rejections.yaml").read_text(encoding="utf-8"))
WHOLE = {"start": "2026-11-02", "end": "2026-12-20"}  # the seven weeks of the fixtures
MARKER = "zzmarkerzz"


def request(metric: str, dimensions=(), filters=None, start=WHOLE["start"], end=WHOLE["end"], limit=50) -> dict:
    body = {"metric": metric, "dimensions": list(dimensions), "start": start, "end": end, "limit": limit}
    if filters is not None:
        body["filters"] = filters
    return body


def allowed(metric, dimensions=(), filters=None, **window) -> dict:
    """The request, grouped by what the metric requires unless a filter already names one value of it."""
    missing = [name for name in metric.requires if name not in dimensions and len((filters or {}).get(name, ())) != 1]
    return request(metric.name, [*dimensions, *missing], filters, **window)


# --- the shape of the SQL ---------------------------------------------------------------------------


def all_requests(model) -> list[dict]:
    """Every metric alone, with each of its dimensions, and with each of its filters."""
    out = []
    for metric in model.metrics.values():
        out.append(allowed(metric))
        out.extend(allowed(metric, [dimension]) for dimension in metric.dimensions)
        out.append(allowed(metric, metric.dimensions[: model.limits.max_dimensions]))
        for name in metric.filters:
            dimension = model.dimensions[name]
            values = list(dimension.values[:2]) if dimension.values else ["true"]
            out.append(allowed(metric, [], {name: values}))
    return out


def test_every_request_is_one_select_on_one_serving_table_with_a_time_predicate_and_a_limit(model):
    requests = all_requests(model)
    assert len(requests) > 80
    for body in requests:
        compiled = compile_request(model, body, "athena")
        statements = sqlglot.parse(compiled.sql, read="athena")
        assert len(statements) == 1, compiled.sql
        tree = statements[0]
        assert isinstance(tree, exp.Select) and not list(tree.find_all(exp.Subquery, exp.Join, exp.Union, exp.With)), compiled.sql
        tables = [(table.db, table.name) for table in tree.find_all(exp.Table)]
        assert tables == [("rl_serve", model.datasets[compiled.dataset].table)], compiled.sql
        assert tree.args["limit"].expression.name == str(body["limit"])
        between = tree.args["where"].find(exp.Between)
        assert between.this.name == model.datasets[compiled.dataset].time_column, "the partition predicate"
        assert compiled.sql.count("?") == len(compiled.parameters) == len(compiled.athena_parameters())
        assert compiled.parameters[:2] == (body["start"], body["end"])
        assert [name for name, _ in compiled.columns] == [*body["dimensions"], body["metric"]]


def test_the_only_literals_in_the_sql_come_from_the_semantic_file(model):
    """No value of a request is text in the query: the dates and the filter values are parameters."""
    body = request("drill_runs", ["drill"], {"drill": ["oom-kill", "silent-stop"], "within_limit": ["false"]}, "2026-12-01", "2026-12-07", 7)
    compiled = compile_request(model, body)
    for value in ("oom-kill", "silent-stop", "2026-12-01", "2026-12-07", "false"):
        assert value not in compiled.sql.lower()
    assert compiled.parameters == ("2026-12-01", "2026-12-07", "oom-kill", "silent-stop", False)
    assert compiled.athena_parameters() == ["'2026-12-01'", "'2026-12-07'", "'oom-kill'", "'silent-stop'", "false"]
    assert compiled.sql.endswith("LIMIT 7")


def test_the_same_request_gives_the_same_sql_whatever_the_order_of_its_keys(model):
    one = request("drill_runs", ["week", "drill"], {"drill": ["oom-kill"], "within_limit": ["true"]})
    other = dict(reversed(list(one.items())))
    other["filters"] = dict(reversed(list(one["filters"].items())))
    assert compile_request(model, one) == compile_request(model, other)
    assert compile_request(model, one).request["filters"] == {"drill": ["oom-kill"], "within_limit": ["true"]}


def test_the_two_dialects_differ_only_in_the_median(model):
    for body in all_requests(model):
        athena, duck = compile_request(model, body, "athena"), compile_request(model, body, "duckdb")
        assert athena.parameters == duck.parameters and athena.columns == duck.columns
        if model.metrics[body["metric"]].aggregation == "median":
            assert "ELEMENT_AT(" in athena.sql and "APPROX" not in athena.sql and " MEDIAN(" in duck.sql
            cut = [re.sub(r", (0\.5 \* \(.*\)|MEDIAN\(.*?\)\)) AS ", ", <median> AS ", " , ".join(["", sql.removeprefix("SELECT ")])) for sql in (athena.sql, duck.sql)]
            assert cut[0] == cut[1] and "<median>" in cut[0]
        else:
            assert athena.sql == duck.sql


def test_the_median_for_athena_is_the_exact_median(model, duck):
    """DuckDB runs the text that goes to Athena. The groups hold odd and even numbers of runs, and one only nulls."""
    kinds = set()
    for metric in model.metrics.values():
        if metric.aggregation != "median":
            continue
        for dimensions in ([], ["week"]):
            body = allowed(metric, dimensions)
            athena = compile_request(model, body, "athena")
            wanted = fixture_db.run(duck, compile_request(model, body, "duckdb"))
            got = duck.execute(fixture_db.on_duckdb(athena.sql), list(athena.parameters)).fetchall()
            assert [row[:-1] for row in got] == [row[:-1] for row in wanted]
            for one, other in zip(got, wanted, strict=True):
                assert one[-1] is other[-1] is None or one[-1] == pytest.approx(other[-1], rel=1e-12), body
            kinds |= {row[-1] is None for row in got}
    assert kinds == {True, False}


def test_a_string_parameter_is_quoted_for_athena_even_if_it_held_a_quote():
    """The second line: no checked value can hold a quote, and the writer doubles one anyway."""
    compiled = compiler.Compiled(sql="?", parameters=("a'b", True, 3), columns=(), metric="m", dataset="d", table="t", dialect="athena", request={})
    assert compiled.athena_parameters() == ["'a''b'", "true", "3"]


# --- the rejected requests ---------------------------------------------------------------------------


def rejected(row: dict) -> dict:
    body = copy.deepcopy(REJECTIONS["base"])
    body.update(copy.deepcopy(row.get("set", {})))
    for key in row.get("unset", []):
        del body[key]
    return body


def test_the_base_request_compiles_and_there_are_at_least_thirty_rows(model):
    compile_request(model, REJECTIONS["base"])
    rows = REJECTIONS["rows"]
    assert [row["id"] for row in rows] == list(range(1, len(rows) + 1)) and len(rows) >= 30
    assert {row["code"] for row in rows} <= compiler.CODES and len({row["code"] for row in rows}) >= 12


@pytest.mark.parametrize("row", REJECTIONS["rows"], ids=lambda row: f"{row['id']:02d}-{row['code']}")
@pytest.mark.parametrize("dialect", compiler.DIALECTS)
def test_a_rejected_request_stays_rejected(model, row, dialect):
    with pytest.raises(Rejected) as caught:
        compile_request(model, rejected(row), dialect)
    assert caught.value.code == row["code"], row["why"]


def test_an_unknown_metric_names_the_public_metrics_and_no_internal_one(model):
    with pytest.raises(Rejected) as caught:
        compile_request(model, request("revenue"))
    assert caught.value.detail == {"metrics": model.metric_names("public")}


def test_a_metric_is_not_read_across_a_dimension_it_requires(model):
    """The cost of B and D together counts the trials D shares with B twice; one of them, or one row for each, is fine."""
    assert {name: metric.requires for name, metric in model.metrics.items() if metric.requires} == {
        "eval_cost_usd": ("config",), "cost_per_correct_task": ("config",),
        "median_detection_seconds": ("drill",), "median_recovery_seconds": ("drill_case",),
    }
    for dimensions, filters in (([], None), (["split"], None), (["week"], {"config": ["B", "D"]}), ([], {"split": ["dev"]})):
        with pytest.raises(Rejected) as caught:
            compile_request(model, request("eval_cost_usd", dimensions, filters))
        assert (caught.value.code, caught.value.detail) == ("dimension_required", {"dimensions": ["config"]})
    for dimensions, filters in ((["config"], None), ([], {"config": ["D"]}), (["config"], {"config": ["B", "D"]})):
        compile_request(model, request("eval_cost_usd", dimensions, filters))


@pytest.mark.parametrize("body", [None, [], "drill_runs", 7, {1: 2}])
def test_a_request_that_is_not_an_object_is_bad_input(model, body):
    with pytest.raises(Rejected) as caught:
        compile_request(model, body)
    assert caught.value.code == "bad_input"


@pytest.mark.parametrize("limit", [0, -1, 51, 5000, True, 1.0, None, "5"])
def test_a_limit_outside_one_to_fifty_is_refused(model, limit):
    with pytest.raises(Rejected) as caught:
        compile_request(model, request("drill_runs", limit=limit))
    assert caught.value.code == "bad_limit"


@pytest.mark.parametrize("key", ["metric", "start", "end"])
def test_text_that_is_not_defined_never_reaches_the_sql(model, key):
    """Whatever replaces a name or a date, the request is refused or the text is absent from the SQL."""
    body = request("drill_runs", ["drill"], {"drill": ["oom-kill"]})
    body[key] = MARKER
    with pytest.raises(Rejected):
        compile_request(model, body)
    for place in ("dimensions", "filters"):
        body = request("drill_runs", ["drill"], {"drill": ["oom-kill"]})
        body[place] = [MARKER] if place == "dimensions" else {"drill": [MARKER]}
        with pytest.raises(Rejected):
            compile_request(model, body)


def test_the_range_limit_counts_both_ends(model):
    first = dt.date(2026, 9, 1)
    longest = first + dt.timedelta(days=model.limits.max_range_days - 1)
    compile_request(model, request("drill_runs", start=first.isoformat(), end=longest.isoformat()))
    with pytest.raises(Rejected) as caught:
        compile_request(model, request("drill_runs", start=first.isoformat(), end=(longest + dt.timedelta(days=1)).isoformat()))
    assert caught.value.code == "range_too_long"
    compile_request(model, request("drill_runs", start="2026-12-20", end="2026-12-20"))


# --- the same request on DuckDB against the fixtures --------------------------------------------------


def rows_of(table: str) -> list[dict]:
    """The fixture rows, typed by hand here: this reading does not use the semantic file or the compiler."""
    typed = []
    with (fixture_db.FIXTURES / f"{table}.csv").open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            out: dict = {}
            for key, value in row.items():
                if value == "":
                    out[key] = None
                elif key.endswith("_date"):
                    out[key] = dt.date.fromisoformat(value)
                elif value in ("true", "false"):
                    out[key] = value == "true"
                else:
                    try:
                        out[key] = float(value) if "." in value else int(value)
                    except ValueError:
                        out[key] = value
            typed.append(out)
    return typed


def _ratio(numerator: float, denominator: float) -> float | None:
    return numerator / denominator if denominator else None


def _median(values) -> float | None:
    present = [value for value in values if value is not None]
    return statistics.median(present) if present else None


def _with_limit(rows: list[dict]) -> list[dict]:
    return [row for row in rows if row["drill"] != "restore-db"]  # the one drill without a detection limit


# What each metric means, written a second time as plain Python over the rows of its table.
REFERENCE = {
    "drill_runs": ("srv_drill_runs", lambda r: len(r)),
    "drills_detected_within_limit": ("srv_drill_runs", lambda r: sum(1 for x in r if x["detection_within_limit"])),
    "share_detected_within_limit": ("srv_drill_runs", lambda r: _ratio(sum(1 for x in r if x["detection_within_limit"]), len(_with_limit(r)))),
    "median_detection_seconds": ("srv_drill_runs", lambda r: _median(x["detection_seconds"] for x in r)),
    "median_recovery_seconds": ("srv_drill_runs", lambda r: _median(x["recovery_seconds"] for x in r)),
    "tool_calls": ("srv_tool_calls", lambda r: sum(1 for x in r if not x["synthetic"])),
    "synthetic_tool_call_ms": ("srv_tool_calls", lambda r: sum(x["duration_ms"] for x in r if x["synthetic"])),
    "tasks_evaluated": ("srv_gate_summary", lambda r: sum(x["tasks"] for x in r)),
    "tasks_correct_majority": ("srv_gate_summary", lambda r: sum(x["correct_majority"] for x in r)),
    "tasks_correct_all": ("srv_gate_summary", lambda r: sum(x["correct_all"] for x in r)),
    "eval_cost_usd": ("srv_gate_summary", lambda r: sum(x["cost_usd"] for x in r)),
    "cost_per_correct_task": ("srv_gate_summary", lambda r: _ratio(sum(x["cost_usd"] for x in r), sum(x["correct_all"] for x in r))),
    "batches_published": ("srv_ingest_lag", lambda r: len(r)),
    "rows_published": ("srv_ingest_lag", lambda r: sum(x["row_count"] for x in r)),
    "median_ingest_lag_seconds": ("srv_ingest_lag", lambda r: _median(x["lag_seconds"] for x in r)),
    "data_drill_runs": ("srv_data_drills", lambda r: len(r)),
    "data_drills_caught_at_expected_stage": ("srv_data_drills", lambda r: sum(1 for x in r if x["caught_at_expected_stage"])),
    "bad_rows_published": ("srv_data_drills", lambda r: sum(x["bad_rows_published"] for x in r)),
    "rule_label_correct_runs": ("srv_data_drills", lambda r: sum(1 for x in r if x["rule_label_correct"])),
}
TIME_COLUMN = {
    "srv_drill_runs": "run_date", "srv_gate_summary": "eval_date", "srv_ingest_lag": "published_date",
    "srv_data_drills": "run_date", "srv_tool_calls": "call_date",
}
COLUMN_OF = {"within_limit": "detection_within_limit"}  # a dimension whose column has another name


def test_the_reference_covers_every_metric(model):
    assert set(REFERENCE) == set(model.metrics)


def _value(row: dict, name: str, table: str):
    day = row[TIME_COLUMN[table]]
    return day if name == "day" else day - dt.timedelta(days=day.weekday()) if name == "week" else row[COLUMN_OF.get(name, name)]


def same_as_the_rows(model, duck, body: dict, rows: list[dict]) -> None:
    """The query of a request gives, for every group, what REFERENCE computes from the rows."""
    table, reference = REFERENCE[body["metric"]]
    got = fixture_db.run(duck, compile_request(model, body, "duckdb"))
    assert len(got) < body["limit"], "nothing is cut off"
    keys = [row[:-1] for row in got]
    assert keys == sorted(set(keys), key=lambda key: [(value is None, value) for value in key]), "each group once, in order, empty last"
    groups: dict = {} if body["dimensions"] else {(): []}  # without a group there is always one row
    for row in rows:
        groups.setdefault(tuple(_value(row, name, table) for name in body["dimensions"]), []).append(row)
    assert set(keys) <= set(groups)
    values = {row[:-1]: row[-1] for row in got}
    for key, group in groups.items():
        number = reference(group)
        if key not in values:  # the metric's own where leaves no row of this group
            assert number in (0, None), key
        elif number is None or values[key] is None:
            assert values[key] is None and number in (0, None), key  # the sum of no rows is null
        else:
            assert float(values[key]) == pytest.approx(number, rel=1e-9), key


@pytest.mark.parametrize("metric", sorted(REFERENCE))
def test_a_metric_over_a_window_is_what_the_rows_say(model, duck, metric):
    table = REFERENCE[metric][0]
    start, end = dt.date(2026, 11, 9), dt.date(2026, 12, 13)  # five of the seven weeks: a range that cuts rows off
    rows = [row for row in rows_of(table) if start <= row[TIME_COLUMN[table]] <= end]
    assert 0 < len(rows) < len(rows_of(table))
    same_as_the_rows(model, duck, allowed(model.metrics[metric], start=start.isoformat(), end=end.isoformat()), rows)


@pytest.mark.parametrize("metric", sorted(REFERENCE))
def test_a_metric_by_each_dimension_and_under_each_filter_is_what_the_rows_say(model, duck, metric):
    rows, definition = rows_of(REFERENCE[metric][0]), model.metrics[metric]
    for name in definition.dimensions:
        same_as_the_rows(model, duck, allowed(definition, [name]), rows)
    for name in definition.filters:
        dimension, column = model.dimensions[name], COLUMN_OF.get(name, name)
        for values in ([dimension.values[0]], list(dimension.values[1:3])) if dimension.values else (["true"], ["false"]):
            wanted = set(values) if dimension.values else {values[0] == "true"}
            same_as_the_rows(model, duck, allowed(definition, [], {name: values}), [row for row in rows if row[column] in wanted])


def test_the_demo_question_of_the_brief(model, duck):
    """"How many drills were detected within the limit last week?" for the week of 2026-12-14."""
    body = request("drills_detected_within_limit", start="2026-12-14", end="2026-12-20")
    rows = [row for row in rows_of("srv_drill_runs") if dt.date(2026, 12, 14) <= row["run_date"] <= dt.date(2026, 12, 20)]
    expected = sum(1 for row in rows if row["detection_within_limit"])
    assert fixture_db.run(duck, compile_request(model, body, "duckdb")) == [(expected,)]
    assert 0 < expected < len(rows), "the fixtures make a forgotten `detection_within_limit` visible"


def test_real_and_synthetic_tool_calls_stay_apart(model, duck):
    """The one table with synthetic rows: the public count leaves them out and the internal metric sees only them."""
    rows = rows_of("srv_tool_calls")
    real = sum(1 for row in rows if not row["synthetic"])
    assert 0 < real < len(rows) - real, "more synthetic rows than real ones, so a forgotten `NOT synthetic` shows"
    assert fixture_db.run(duck, compile_request(model, request("tool_calls"), "duckdb")) == [(real,)]
    for name, metric in model.metrics.items():
        columns = model.datasets[metric.dataset].columns
        assert ("synthetic" in columns) == (metric.dataset == "tool_calls"), name
        if "synthetic" in columns:
            assert metric.where is not None and "synthetic" in metric.where.sql(), f"{name} must say which rows it counts"


def test_the_limit_cuts_the_rows(model, duck):
    full = fixture_db.run(duck, compile_request(model, request("batches_published", ["day"]), "duckdb"))
    cut = fixture_db.run(duck, compile_request(model, request("batches_published", ["day"], limit=5), "duckdb"))
    assert len(full) > 5 and cut == full[:5]
