"""The compiler: a metric request becomes one SELECT (Brief 14, PLAN.md A5, decisions D5 and D6).

    compile_request(model, request, dialect="athena") -> Compiled(sql, parameters, columns, ...)

A request is the JSON object of the tool query_metric without session_id:

    {"metric": "drill_runs", "dimensions": ["drill"], "filters": {"drill": ["oom-kill"]},
     "start": "2026-12-14", "end": "2026-12-20", "limit": 50}

`filters` is optional; every other key is required. start and end are ISO dates, both inclusive.

What comes out is always this shape, and nothing else:

    SELECT <dimensions>, <aggregate> AS "<metric>"
    FROM "<database>"."<table>"
    WHERE "<time column>" BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)   -- the partition predicate
      [AND <the metric's own where>] [AND "<column>" IN (?, ...)] ...
    [GROUP BY 1, ...] [ORDER BY 1, ...]
    LIMIT <n>

How a value reaches the query:
  - Names (metric, dimension, filter) are looked up in the semantic file. The query is built from the
    file's own table, column and expression, never from the text of the request.
  - A filter value is checked first: against the dimension's allowed values, or as a boolean or an
    integer. Then it is a bound parameter (`?`), not text in the query.
  - start and end are parsed as dates and are bound parameters too.
  - limit is an integer between 1 and limits.max_rows and is the only request value written into the SQL.
The query is a sqlglot tree rendered once; no string of the request is ever concatenated into SQL.

Anything the semantic file does not define is refused with Rejected(code): the codes are the closed set
CODES below. Rejected.detail holds data the caller may show (for unknown_metric, the defined metrics).

A metric with `requires` is not read across a dimension: the cost of all configurations together would count
the trials that D shares with B twice, and the drills measure recovery from different moments. The request must
group by that dimension or filter it to one value; else it is refused with dimension_required.

Two dialects: "athena" (what runs) and "duckdb" (the same request against the fixtures, in tests). The only
difference is the median: MEDIAN(x) on DuckDB, the expression ATHENA_MEDIAN on Athena. Both are the exact
median, for an even number of values the mean of the two in the middle, as data-interfaces-v1.md (section 8.2)
defines it for the marts. Athena has no function for that. approx_percentile returns one of the two values, and
a drill has two to four runs, so the tool and the mart would show different numbers.

Athena takes execution parameters as SQL literals in text form; Compiled.athena_parameters() writes
them: 'text' with quotes doubled, true/false, digits. A string parameter can only be an allowed value
or an ISO date, so it never holds a quote; the doubling is the second line.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

from semantic.model import Dimension, Metric, Model

DIALECTS = ("athena", "duckdb")
REQUIRED = ("metric", "dimensions", "start", "end", "limit")
OPTIONAL = ("filters",)

CODES = frozenset({
    "bad_input",              # not an object, or a value of the wrong JSON type
    "missing_argument",       # a required key is absent
    "unknown_argument",       # a key the tool does not have
    "unknown_metric",         # detail: {"metrics": [...]} the defined metrics
    "unknown_dimension",      # not a dimension of the semantic file
    "dimension_not_allowed",  # a dimension the metric does not allow
    "duplicate_dimension",
    "too_many_dimensions",
    "dimension_required",     # detail: the dimensions to group by or to filter to one value
    "unknown_filter",         # not a dimension of the semantic file
    "filter_not_allowed",     # a filter the metric does not allow
    "bad_filter_value",       # not an allowed value, an empty list, a repeated value, or the wrong type
    "too_many_filter_values",
    "bad_date",               # start or end is not YYYY-MM-DD
    "bad_range",              # end before start
    "range_too_long",         # more than limits.max_range_days
    "bad_limit",              # not an integer from 1 to limits.max_rows
})

SQL_TYPES = {"string": "varchar", "integer": "bigint", "double": "double", "boolean": "boolean", "date": "date"}


# X stands for the measured column. ARRAY_AGG skips nulls here; with no value left the result is null.
ATHENA_MEDIAN = sqlglot.parse_one(
    "0.5 * (ELEMENT_AT(ARRAY_SORT(ARRAY_AGG(X) FILTER(WHERE NOT X IS NULL)), (COUNT(X) + 1) / 2)"
    " + ELEMENT_AT(ARRAY_SORT(ARRAY_AGG(X) FILTER(WHERE NOT X IS NULL)), COUNT(X) / 2 + 1))",
    read="athena",
)


class Rejected(Exception):
    """The request asks for something the semantic file does not define."""

    def __init__(self, code: str, detail: dict | None = None):
        if code not in CODES:
            raise ValueError(f"unknown rejection code: {code!r}")
        super().__init__(code)
        self.code = code
        self.detail = detail or {}


@dataclass(frozen=True)
class Compiled:
    sql: str
    parameters: tuple  # str (an allowed value or an ISO date), bool or int, in the order of the `?`
    columns: tuple[tuple[str, str], ...]  # (name, type) of the result: the dimensions, then the metric
    metric: str
    dataset: str
    table: str
    dialect: str
    request: dict = field(compare=False)  # the checked request, normalised: what was compiled

    def athena_parameters(self) -> list[str]:
        """The parameters as Athena's ExecutionParameters: one SQL literal each, as text."""
        out = []
        for value in self.parameters:
            if isinstance(value, bool):
                out.append("true" if value else "false")
            elif isinstance(value, int):
                out.append(str(value))
            else:
                out.append("'" + value.replace("'", "''") + "'")
        return out


# --- checking the request -------------------------------------------------------------------------


def _date(value: object) -> dt.date:
    if not isinstance(value, str) or len(value) != 10:
        raise Rejected("bad_date")
    try:
        parsed = dt.date.fromisoformat(value)
    except ValueError:
        raise Rejected("bad_date") from None
    if parsed.isoformat() != value:
        raise Rejected("bad_date")
    return parsed


def _filter_values(dimension: Dimension, values: object, model: Model) -> list:
    """The checked values of one filter, typed for the column."""
    if not isinstance(values, list):
        raise Rejected("bad_input", {"filter": dimension.name})
    if not values:
        raise Rejected("bad_filter_value", {"filter": dimension.name})
    if len(values) > model.limits.max_filter_values:
        raise Rejected("too_many_filter_values", {"filter": dimension.name})
    checked: list = []
    for value in values:
        if not isinstance(value, str):
            raise Rejected("bad_input", {"filter": dimension.name})
        if dimension.values is not None:
            if value not in dimension.values:
                raise Rejected("bad_filter_value", {"filter": dimension.name, "values": list(dimension.values)})
            typed: object = value
        elif dimension.type == "boolean":
            if value not in ("true", "false"):
                raise Rejected("bad_filter_value", {"filter": dimension.name, "values": ["true", "false"]})
            typed = value == "true"
        elif dimension.type == "integer":
            if not (value.isascii() and value.isdigit() and len(value) <= 9):
                raise Rejected("bad_filter_value", {"filter": dimension.name})
            typed = int(value)
        else:  # the loader allows no other kind of column dimension
            raise ValueError(f"dimension {dimension.name}: no rule for its values")
        if typed in checked:
            raise Rejected("bad_filter_value", {"filter": dimension.name})
        checked.append(typed)
    return checked


def check(model: Model, request: object) -> tuple[Metric, list[Dimension], dict[str, list], dt.date, dt.date, int]:
    """The parts of a valid request, or Rejected."""
    if not isinstance(request, dict) or not all(isinstance(key, str) for key in request):
        raise Rejected("bad_input")
    unknown = sorted(set(request) - set(REQUIRED) - set(OPTIONAL))
    if unknown:
        raise Rejected("unknown_argument", {"arguments": unknown})
    missing = [key for key in REQUIRED if key not in request]
    if missing:
        raise Rejected("missing_argument", {"arguments": missing})

    name = request["metric"]
    if not isinstance(name, str):
        raise Rejected("bad_input", {"argument": "metric"})
    metric = model.metrics.get(name)
    if metric is None:
        raise Rejected("unknown_metric", {"metrics": model.metric_names("public")})

    names = request["dimensions"]
    if not isinstance(names, list) or not all(isinstance(item, str) for item in names):
        raise Rejected("bad_input", {"argument": "dimensions"})
    if len(names) > model.limits.max_dimensions:
        raise Rejected("too_many_dimensions")
    dimensions: list[Dimension] = []
    for item in names:
        dimension = model.dimensions.get(item)
        if dimension is None:
            raise Rejected("unknown_dimension", {"dimensions": list(metric.dimensions)})
        if item not in metric.dimensions:
            raise Rejected("dimension_not_allowed", {"dimensions": list(metric.dimensions)})
        if dimension in dimensions:
            raise Rejected("duplicate_dimension")
        dimensions.append(dimension)

    raw_filters = request.get("filters", {})
    if not isinstance(raw_filters, dict):
        raise Rejected("bad_input", {"argument": "filters"})
    filters: dict[str, list] = {}
    for item in sorted(raw_filters, key=str):  # a fixed order, so the same request gives the same SQL
        dimension = model.dimensions.get(item) if isinstance(item, str) else None
        if dimension is None:
            raise Rejected("unknown_filter", {"filters": list(metric.filters)})
        if item not in metric.filters:
            raise Rejected("filter_not_allowed", {"filters": list(metric.filters)})
        filters[item] = _filter_values(dimension, raw_filters[item], model)

    open_dimensions = [item for item in metric.requires if item not in names and len(filters.get(item, ())) != 1]
    if open_dimensions:
        raise Rejected("dimension_required", {"dimensions": open_dimensions})

    start, end = _date(request["start"]), _date(request["end"])
    if end < start:
        raise Rejected("bad_range")
    if (end - start).days + 1 > model.limits.max_range_days:
        raise Rejected("range_too_long", {"max_range_days": model.limits.max_range_days})

    limit = request["limit"]
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= model.limits.max_rows:
        raise Rejected("bad_limit", {"max_rows": model.limits.max_rows})
    return metric, dimensions, filters, start, end, limit


# --- building the query ---------------------------------------------------------------------------


def _column(name: str) -> exp.Column:
    return exp.column(name, quoted=True)


def _date_parameter() -> exp.Cast:
    return exp.Cast(this=exp.Placeholder(), to=exp.DataType.build("date"))


def _double(expression: exp.Expression) -> exp.Cast:
    return exp.Cast(this=expression, to=exp.DataType.build("double"))


def _dimension_expression(dimension: Dimension, time_column: str) -> exp.Expression:
    if dimension.time_grain == "day":
        return _column(time_column)
    if dimension.time_grain == "week":
        truncated = exp.Anonymous(this="DATE_TRUNC", expressions=[exp.Literal.string("week"), _column(time_column)])
        return exp.Cast(this=truncated, to=exp.DataType.build("date"))
    return _column(dimension.column)


def _aggregate(metric: Metric, dialect: str, columns: dict[str, str]) -> tuple[exp.Expression, str]:
    """The aggregate of a metric and the type of its result."""
    if metric.aggregation == "count":
        return exp.Count(this=exp.Star()), "integer"
    if metric.aggregation == "sum":
        # The sum of a column has the column's type; the sum of any other expression is just a number.
        of_column = isinstance(metric.expression, exp.Column)
        return exp.Sum(this=metric.expression.copy()), columns[metric.expression.name] if of_column else "number"
    if metric.aggregation == "avg":
        return exp.Avg(this=_double(metric.expression.copy())), "double"
    if metric.aggregation == "median":
        value = _double(metric.expression.copy())
        if dialect == "duckdb":
            return exp.Anonymous(this="MEDIAN", expressions=[value]), "double"
        return ATHENA_MEDIAN.transform(lambda node: value.copy() if isinstance(node, exp.Column) else node), "double"
    if metric.aggregation == "ratio":
        numerator = _double(exp.Sum(this=metric.numerator.copy()))
        denominator = exp.Nullif(this=exp.Sum(this=metric.denominator.copy()), expression=exp.Literal.number(0))
        return exp.Div(this=numerator, expression=denominator), "double"
    raise ValueError(f"metric {metric.name}: no rule for aggregation {metric.aggregation!r}")


def compile_request(model: Model, request: object, dialect: str = "athena") -> Compiled:
    """One SELECT for a valid request, or Rejected."""
    if dialect not in DIALECTS:
        raise ValueError(f"dialect is one of {DIALECTS}")
    metric, dimensions, filters, start, end, limit = check(model, request)
    dataset = model.datasets[metric.dataset]

    parameters: list = [start.isoformat(), end.isoformat()]
    conditions: list[exp.Expression] = [exp.Between(this=_column(dataset.time_column), low=_date_parameter(), high=_date_parameter())]
    if metric.where is not None:
        conditions.append(exp.Paren(this=metric.where.copy()))
    for name, values in filters.items():
        conditions.append(exp.In(this=_column(model.dimensions[name].column), expressions=[exp.Placeholder() for _ in values]))
        parameters.extend(values)

    aggregate, result_type = _aggregate(metric, dialect, dataset.columns)
    projections = [exp.alias_(_dimension_expression(d, dataset.time_column), d.name, quoted=True) for d in dimensions]
    projections.append(exp.alias_(aggregate, metric.name, quoted=True))

    query = exp.select(*projections).from_(exp.table_(dataset.table, db=model.database, quoted=True)).where(exp.and_(*conditions))
    ordinals = [exp.Literal.number(position) for position in range(1, len(dimensions) + 1)]
    if ordinals:
        query = query.group_by(*ordinals).order_by(*[ordinal.copy() for ordinal in ordinals])
    query = query.limit(limit)

    sql = query.sql(dialect=dialect)
    if sql.count("?") != len(parameters):  # a guard on this module itself, not on the request
        raise AssertionError("the placeholders and the parameters differ in number")
    normalised = {
        "metric": metric.name, "dimensions": [d.name for d in dimensions],
        "filters": {name: [str(v).lower() if isinstance(v, bool) else str(v) for v in values] for name, values in filters.items()},
        "start": start.isoformat(), "end": end.isoformat(), "limit": limit,
    }
    columns = tuple((d.name, d.type) for d in dimensions) + ((metric.name, result_type),)
    return Compiled(sql=sql, parameters=tuple(parameters), columns=columns, metric=metric.name, dataset=dataset.name,
                    table=dataset.table, dialect=dialect, request=normalised)
