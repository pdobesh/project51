"""The comparison rules (PLAN.md B2), and that the fixtures make a mistake visible: a dropped filter, a
dropped `where` or a wrong value changes the number."""

from __future__ import annotations

import datetime as dt
import decimal

import pytest
from sqlglot import exp

from evals.data_qa.compare import REL_TOL, compare
from semantic import fixture_db
from semantic.compile import compile_request

WHOLE = {"start": "2026-11-02", "end": "2026-12-20", "limit": 50}


# --- the rules --------------------------------------------------------------------------------------


def test_rule_1_column_names_do_not_exist_and_column_order_is_free():
    gold = [["oom-kill", 3], ["silent-stop", 5]]
    assert compare([[3, "oom-kill"], [5, "silent-stop"]], gold)
    assert compare([("oom-kill", 3), ("silent-stop", 5)], gold)
    assert not compare([[5, "oom-kill"], [3, "silent-stop"]], gold), "one reordering for all rows, not one per row"
    assert not compare([[3, "oom-kill"], ["silent-stop", 5]], gold)


def test_rule_2_rows_are_a_multiset_and_order_counts_only_when_asked():
    gold = [["a", 1], ["b", 2], ["c", 3]]
    shuffled = [["c", 3], ["a", 1], ["b", 2]]
    assert compare(shuffled, gold) and compare(gold, gold, ordered=True)
    verdict = compare(shuffled, gold, ordered=True)
    assert not verdict and verdict.reason == "the rows are in another order"
    assert not compare([["a", 1], ["b", 2]], gold) and not compare(gold + [["d", 4]], gold)
    assert not compare([["a", 1], ["a", 1], ["c", 3]], gold), "a repeated row does not stand in for a missing one"
    assert compare([[1], [1], [2]], [[1], [2], [1]]) and not compare([[1], [2], [2]], [[1], [1], [2]])


def test_rule_3_integers_are_exact_and_floats_have_a_stated_tolerance():
    assert compare([[7]], [[7]]) and not compare([[7]], [[8]])
    assert not compare([[10_000_000]], [[10_000_001]]), "a count is never 'close enough'"
    assert compare([[0.5000001]], [[0.5]]) and not compare([[0.5001]], [[0.5]])
    assert compare([[123.4]], [[123.4 * (1 + REL_TOL / 2)]]) and not compare([[123.4]], [[123.4 * (1 + REL_TOL * 3)]])
    assert compare([[7.0]], [[7]]) and compare([[decimal.Decimal("7")]], [[7]]) and compare([[decimal.Decimal("0.50")]], [[0.5]])
    assert compare([[0.0]], [[0]]) and compare([[1e-12]], [[0.0]]) and not compare([[1e-6]], [[0.0]])


def test_rule_4_types_do_not_convert():
    assert not compare([[True]], [[1]]) and not compare([[1]], [[True]]) and compare([[True]], [[True]])
    assert not compare([["5"]], [[5]]) and not compare([[5]], [["5"]])
    assert not compare([["Oom-Kill"]], [["oom-kill"]])
    assert compare([[dt.date(2026, 12, 14)]], [["2026-12-14"]]) and not compare([["2026-12-15"]], [["2026-12-14"]])
    assert compare([[None]], [[None]]) and not compare([[None]], [[0]]) and not compare([[0]], [[None]])


def test_rule_5_empty_is_never_equal_and_gold_is_never_empty():
    assert not compare([], [[1]]) and compare([], [[1]]).reason == "no rows"
    with pytest.raises(ValueError):
        compare([[1]], [])
    with pytest.raises(ValueError):
        compare([[1]], [[]])


def test_the_reason_says_which_shape_differs():
    assert compare([[1], [2]], [[1]]).reason == "2 rows, gold has 1"
    assert compare([[1, 2]], [[1]]).reason == "2 columns, gold has 1"
    assert compare([[2]], [[1]]).reason == "the values differ"


@pytest.mark.parametrize("bad", [[[float("nan")]], [[dt.datetime(2026, 12, 14, 1)]], [[{"a": 1}]], [[1], [1, 2]], "rows", [1, 2]])
def test_a_result_that_is_not_a_table_of_served_types_raises(bad):
    with pytest.raises(ValueError):
        compare(bad, [[1]])


# --- the fixtures make mistakes visible -----------------------------------------------------------------


def run(model, duck, request: dict) -> list[tuple]:
    return fixture_db.run(duck, compile_request(model, request, "duckdb"))


def test_dropping_a_metrics_own_where_changes_the_number(model, duck):
    """A gold query that forgets `NOT synthetic`, or counts every run as detected or caught, gives another result."""
    checked = 0
    for metric in model.metrics.values():
        if metric.where is None or metric.name == "synthetic_tool_call_ms":  # a real call has no duration to add
            continue
        compiled = compile_request(model, {"metric": metric.name, "dimensions": [], **WHOLE}, "duckdb")
        right = duck.execute(compiled.sql, list(compiled.parameters)).fetchall()
        without = compiled.sql.replace(f" AND ({metric.where.sql(dialect='duckdb')})", "")
        assert without != compiled.sql, metric.name
        wrong = duck.execute(without, list(compiled.parameters)).fetchall()
        assert not compare(wrong, right), f"{metric.name}: the fixtures do not show a dropped where"
        checked += 1
    assert checked == sum(1 for metric in model.metrics.values() if metric.where is not None) - 1 >= 5


def test_every_filter_value_changes_the_number(model, duck):
    """Under each allowed value of each filter a metric differs from the unfiltered one, so a missing filter shows."""
    checked = 0
    for metric in model.metrics.values():
        groups = list(metric.requires)
        total = run(model, duck, {"metric": metric.name, "dimensions": groups, **WHOLE})
        for name in metric.filters:
            dimension = model.dimensions[name]
            for value in dimension.values or ("true", "false"):
                filtered = run(model, duck, {"metric": metric.name, "dimensions": groups, "filters": {name: [value]}, **WHOLE})
                if not filtered or filtered[0][-1] is None:
                    continue  # no row under this value and the metric's where: nothing to compare
                assert not compare(filtered, total), f"{metric.name} / {name}={value}: same as without the filter"
                checked += 1
    assert checked > 100


def test_a_range_one_week_off_changes_every_count(model, duck):
    for metric in model.metrics.values():
        if metric.aggregation != "count":
            continue
        this = run(model, duck, {"metric": metric.name, "dimensions": ["week"], "start": "2026-12-07", "end": "2026-12-20", "limit": 50})
        earlier = run(model, duck, {"metric": metric.name, "dimensions": ["week"], "start": "2026-11-30", "end": "2026-12-13", "limit": 50})
        assert this and earlier and not compare(earlier, this), metric.name


def test_the_where_of_a_metric_renders_the_way_the_test_above_removes_it(model):
    for metric in model.metrics.values():
        if metric.where is not None:
            assert isinstance(metric.where, exp.Expression) and ";" not in metric.where.sql(dialect="duckdb")
