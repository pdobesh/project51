"""The comparison rules of the suite data_qa (Brief 14, PLAN.md B2). Committed before the first agent run;
a change of this file changes the configuration hash and needs a new live run.

    compare(actual, gold, ordered=False) -> Verdict(equal, reason)

`actual` is the rows an arm delivered, `gold` the rows of the reviewed query on the pinned release. A row
is a list of values. The rules:

  1. Column names are ignored. So is the order of the columns: the two results are equal if SOME
     reordering of the actual columns makes them equal. (The tool puts the dimensions in the order of
     the request, and a question does not say which dimension comes first.)
  2. Rows are compared as a multiset: every gold row is matched by exactly one actual row. This is the
     brief's set equality, and stricter where a result repeats a row. The order of the rows is ignored
     unless the question asks for an order (`ordered: true` in the question set); then the rows must
     match in sequence.
  3. Numbers: two integers are equal only if they are the same integer. If either is a float, they are
     equal within REL_TOL of the larger magnitude, or within ABS_TOL near zero. An average, a
     median and a ratio are doubles, rounded differently by each engine; the tolerance is for them.
  4. A boolean equals only the same boolean (true is not 1). Text equals only the same text, case and all
     (a date is its ISO text). A number never equals text ("5" is not 5). Null equals only null.
  5. A gold result is never empty (the question set's validator enforces it), so an empty actual result
     is never equal.

Not compared: the sentence around the rows. An arm is graded on the rows of the query it cites.

The matching of rule 2 is greedy: each gold row takes the first unmatched actual row equal to it. With a
tolerance, equality is not transitive, so in principle a greedy match can fail where another would
succeed; that needs two rows whose numbers differ by less than the tolerance, which no result of a
GROUP BY over these tables has. If it happens, the verdict is "not equal", the safe side.
"""

from __future__ import annotations

import datetime as dt
import decimal
import itertools
import math
from dataclasses import dataclass

REL_TOL = 1e-6
ABS_TOL = 1e-9
MAX_COLUMNS = 6  # 720 column orders at most; a result of the metric tool has at most 4 columns


@dataclass(frozen=True)
class Verdict:
    equal: bool
    reason: str  # "equal", or the first rule that failed

    def __bool__(self) -> bool:
        return self.equal


def normalise(value: object) -> object:
    """A value in the form the rules compare: None, bool, int, float or str."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise ValueError("NaN and infinity are not results")
        return value
    if isinstance(value, decimal.Decimal):
        return int(value) if value == value.to_integral_value() and value.as_tuple().exponent >= 0 else float(value)
    if isinstance(value, dt.datetime):
        raise ValueError("a timestamp is not a served type")
    if isinstance(value, dt.date):
        return value.isoformat()
    raise ValueError(f"no rule for a value of type {type(value).__name__}")


def value_equal(a: object, b: object) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, str) or isinstance(b, str):
        return isinstance(a, str) and isinstance(b, str) and a == b
    if isinstance(a, int) and isinstance(b, int):
        return a == b
    return math.isclose(a, b, rel_tol=REL_TOL, abs_tol=ABS_TOL)


def _row_equal(a: tuple, b: tuple) -> bool:
    return all(value_equal(x, y) for x, y in zip(a, b, strict=True))


def _rows_equal(actual: list[tuple], gold: list[tuple], ordered: bool) -> bool:
    if ordered:
        return all(_row_equal(a, g) for a, g in zip(actual, gold, strict=True))
    unmatched = list(actual)
    for wanted in gold:
        for index, candidate in enumerate(unmatched):
            if _row_equal(candidate, wanted):
                del unmatched[index]
                break
        else:
            return False
    return True


def _table(rows: object, name: str) -> list[tuple]:
    if not isinstance(rows, (list, tuple)):
        raise ValueError(f"{name}: not a list of rows")
    table = []
    for row in rows:
        if not isinstance(row, (list, tuple)):
            raise ValueError(f"{name}: a row is not a list")
        table.append(tuple(normalise(value) for value in row))
    widths = {len(row) for row in table}
    if len(widths) > 1:
        raise ValueError(f"{name}: rows of different widths")
    return table


def compare(actual: object, gold: object, ordered: bool = False) -> Verdict:
    actual_rows, gold_rows = _table(actual, "actual"), _table(gold, "gold")
    if not gold_rows or not gold_rows[0]:
        raise ValueError("gold: a gold result is never empty")
    if not actual_rows:
        return Verdict(False, "no rows")
    if len(actual_rows) != len(gold_rows):
        return Verdict(False, f"{len(actual_rows)} rows, gold has {len(gold_rows)}")
    width = len(gold_rows[0])
    if len(actual_rows[0]) != width:
        return Verdict(False, f"{len(actual_rows[0])} columns, gold has {width}")
    if width > MAX_COLUMNS:
        raise ValueError(f"more than {MAX_COLUMNS} columns")
    in_some_order = False
    for order in itertools.permutations(range(width)):
        reordered = [tuple(row[index] for index in order) for row in actual_rows]
        if _rows_equal(reordered, gold_rows, ordered):
            return Verdict(True, "equal")
        in_some_order = in_some_order or (ordered and _rows_equal(reordered, gold_rows, False))
    return Verdict(False, "the rows are in another order" if in_some_order else "the values differ")
