"""Load and check the semantic file (Brief 14, PLAN.md A4).

    python -m semantic.model            check semantic/rl_semantic.yaml, print its SHA-256 and a summary
    python -m semantic.model --sha256   print only the SHA-256

load() returns a Model or raises SemanticError. A Model is what every reader uses: the compiler, the
tool schema generator, the Cedar renderer and the evaluation. Nothing else reads the YAML.

Two checks, in this order:
  1. the shape, against semantic/semantic.schema.json;
  2. the cross-checks the schema cannot carry: a metric's dataset exists; its dimensions and filters
     belong to that dataset (or are a time grain; a time grain is never a filter); an expression or
     `where` parses as one scalar SQL expression made only of columns of the dataset, literals, CASE,
     comparison, arithmetic and AND/OR/NOT; a column dimension names a column of the right type;
     `requires` names dimensions of the metric that it can also filter on.

Expressions are parsed once here and kept as sqlglot trees; the compiler copies them into the query
and never parses text that came from a request.

sha256() is the hash of the file's bytes with CRLF and CR turned into LF, so a checkout on Windows gives
the same value as CI. It is part of the configuration hash of every evaluation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import sqlglot
import yaml
from sqlglot import exp

HERE = Path(__file__).resolve().parent
PATH = HERE / "rl_semantic.yaml"
SCHEMA_PATH = HERE / "semantic.schema.json"

# The node types a metric expression may hold. Anything else (a function call, a subquery, a star, a
# placeholder) is refused when the file is loaded.
ALLOWED_NODES = (
    exp.Column, exp.Identifier, exp.Literal, exp.Boolean, exp.Null, exp.Paren,
    exp.Case, exp.If, exp.And, exp.Or, exp.Not,
    exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Is,
    exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Neg,
)
NUMERIC = {"integer", "double"}


class SemanticError(Exception):
    """The semantic file is not valid. The message names the place."""


@dataclass(frozen=True)
class Limits:
    max_rows: int
    max_range_days: int
    max_dimensions: int
    max_filter_values: int
    default_order: str


@dataclass(frozen=True)
class Dataset:
    name: str
    table: str
    grain: str
    time_column: str
    columns: dict[str, str]


@dataclass(frozen=True)
class Dimension:
    name: str
    meaning: str
    time_grain: str | None = None  # "day" or "week": derived from the dataset's time column
    dataset: str | None = None
    column: str | None = None
    values: tuple[str, ...] | None = None  # the allowed values of a string column
    type: str = "string"  # string (with values), boolean, integer, or date for a time grain

    @property
    def is_time_grain(self) -> bool:
        return self.time_grain is not None


@dataclass(frozen=True)
class Metric:
    name: str
    dataset: str
    meaning: str
    aggregation: str
    unit: str
    visibility: str
    dimensions: tuple[str, ...]
    filters: tuple[str, ...]
    synonyms: tuple[str, ...]
    sample_questions: tuple[str, ...]
    requires: tuple[str, ...] = ()  # never read across these: group by each, or filter it to one value
    expression: exp.Expression | None = None
    numerator: exp.Expression | None = None
    denominator: exp.Expression | None = None
    where: exp.Expression | None = None


@dataclass(frozen=True)
class Model:
    database: str
    limits: Limits
    datasets: dict[str, Dataset]
    dimensions: dict[str, Dimension]
    metrics: dict[str, Metric]
    sha256: str

    def metric_names(self, *visibility: str) -> list[str]:
        """The metric names, sorted; with arguments, only those of the given visibilities."""
        return sorted(name for name, metric in self.metrics.items() if not visibility or metric.visibility in visibility)

    def dimension_names(self) -> list[str]:
        return sorted(self.dimensions)

    def filter_names(self) -> list[str]:
        """Every dimension that some metric accepts as a filter, sorted."""
        return sorted({name for metric in self.metrics.values() for name in metric.filters})


def sha256(path: Path = PATH) -> str:
    """SHA-256 of the file with line endings as LF."""
    data = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return hashlib.sha256(data).hexdigest()


def _expression(text: str, dataset: Dataset, where: str) -> exp.Expression:
    """One scalar expression over the dataset's columns, or SemanticError."""
    try:
        statements = sqlglot.parse(text, read="trino")
    except sqlglot.errors.SqlglotError as err:
        raise SemanticError(f"{where}: {text!r} does not parse: {err}") from None
    if len(statements) != 1 or statements[0] is None:
        raise SemanticError(f"{where}: {text!r} is not one expression")
    tree = statements[0]
    for node in tree.walk():
        if not isinstance(node, ALLOWED_NODES):
            raise SemanticError(f"{where}: {text!r} uses {type(node).__name__}, which is not allowed")
        if isinstance(node, exp.Column):
            if node.table or node.name not in dataset.columns:
                raise SemanticError(f"{where}: {text!r} reads {node.sql()!r}, not a column of {dataset.name}")
    for column in tree.find_all(exp.Column):
        column.this.set("quoted", True)
    return tree


def load(path: Path = PATH, *, check_shape: bool = True) -> Model:
    """The model of a semantic file. check_shape=False skips the JSON Schema check and with it the import
    of jsonschema: only the tool function does that, on the file its package was built and tested with
    (tools/package_lambda.py refuses to build a zip from a file that does not pass the full check)."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as err:
        raise SemanticError(f"{path.name}: not valid YAML: {err}") from None
    if check_shape:
        import jsonschema

        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        errors = sorted(jsonschema.Draft202012Validator(schema).iter_errors(raw), key=lambda e: list(e.absolute_path))
        if errors:
            first = errors[0]
            place = "/".join(str(part) for part in first.absolute_path) or "(top level)"
            raise SemanticError(f"{path.name}: {place}: {first.message}")

    datasets = {name: Dataset(name=name, **body) for name, body in raw["datasets"].items()}
    tables = [dataset.table for dataset in datasets.values()]
    if len(set(tables)) != len(tables):
        raise SemanticError("datasets: two datasets name the same table")
    for dataset in datasets.values():
        if dataset.columns.get(dataset.time_column) != "date":
            raise SemanticError(f"datasets/{dataset.name}: time_column {dataset.time_column!r} is not a date column")

    dimensions: dict[str, Dimension] = {}
    for name, body in raw["dimensions"].items():
        if "time_grain" in body:
            dimensions[name] = Dimension(name=name, meaning=body["meaning"], time_grain=body["time_grain"], type="date")
            continue
        dataset = datasets.get(body["dataset"])
        if dataset is None:
            raise SemanticError(f"dimensions/{name}: no dataset {body['dataset']!r}")
        column_type = dataset.columns.get(body["column"])
        expected = "string" if "values" in body else body["type"]
        if column_type != expected:
            raise SemanticError(f"dimensions/{name}: column {body['column']!r} of {dataset.name} is {column_type}, expected {expected}")
        dimensions[name] = Dimension(
            name=name, meaning=body["meaning"], dataset=dataset.name, column=body["column"],
            values=tuple(body["values"]) if "values" in body else None, type=expected,
        )

    metrics: dict[str, Metric] = {}
    for name, body in raw["metrics"].items():
        where = f"metrics/{name}"
        if name in dimensions:
            raise SemanticError(f"{where}: a dimension has the same name")
        dataset = datasets.get(body["dataset"])
        if dataset is None:
            raise SemanticError(f"{where}: no dataset {body['dataset']!r}")
        for kind in ("dimensions", "filters"):
            for dimension_name in body[kind]:
                dimension = dimensions.get(dimension_name)
                if dimension is None:
                    raise SemanticError(f"{where}/{kind}: no dimension {dimension_name!r}")
                if dimension.is_time_grain:
                    if kind == "filters":
                        raise SemanticError(f"{where}/filters: {dimension_name!r} is a time grain; the time range filters time")
                elif dimension.dataset != dataset.name:
                    raise SemanticError(f"{where}/{kind}: {dimension_name!r} belongs to {dimension.dataset}, not {dataset.name}")
        requires = tuple(body.get("requires", ()))
        for dimension_name in requires:
            if dimension_name not in body["dimensions"] or dimension_name not in body["filters"]:
                raise SemanticError(f"{where}/requires: {dimension_name!r} must be a dimension and a filter of the metric")
        parsed = {key: _expression(body[key], dataset, f"{where}/{key}") for key in ("expression", "numerator", "denominator", "where") if key in body}
        metrics[name] = Metric(
            name=name, dataset=dataset.name, meaning=body["meaning"], aggregation=body["aggregation"], unit=body["unit"],
            visibility=body["visibility"], dimensions=tuple(body["dimensions"]), filters=tuple(body["filters"]),
            synonyms=tuple(body["synonyms"]), sample_questions=tuple(body["sample_questions"]), requires=requires, **parsed,
        )

    limits = Limits(**raw["limits"])
    if not any(metric.visibility == "public" for metric in metrics.values()):
        raise SemanticError("metrics: no public metric")
    return Model(database=raw["database"], limits=limits, datasets=datasets, dimensions=dimensions, metrics=metrics, sha256=sha256(path))


def describe(model: Model, *visibility: str) -> dict:
    """The datasets, metrics and dimensions as data: the body of the tool describe_dataset. With
    arguments, only metrics of the given visibilities and the dimensions they use."""
    names = model.metric_names(*visibility)
    used = {name for metric in names for name in (*model.metrics[metric].dimensions, *model.metrics[metric].filters)}
    return {
        "database": model.database,
        "limits": {
            "max_rows": model.limits.max_rows,
            "max_range_days": model.limits.max_range_days,
            "max_dimensions": model.limits.max_dimensions,
            "max_filter_values": model.limits.max_filter_values,
            "default_order": model.limits.default_order,
        },
        "datasets": [
            {"name": dataset.name, "grain": dataset.grain, "time_column": dataset.time_column}
            for dataset in sorted(model.datasets.values(), key=lambda d: d.name)
            if any(model.metrics[metric].dataset == dataset.name for metric in names)
        ],
        "dimensions": [
            {
                "name": dimension.name, "meaning": dimension.meaning, "type": dimension.type,
                **({"values": list(dimension.values)} if dimension.values else {}),
            }
            for dimension in sorted(model.dimensions.values(), key=lambda d: d.name) if dimension.name in used
        ],
        "metrics": [
            {
                "name": metric.name, "dataset": metric.dataset, "meaning": metric.meaning, "unit": metric.unit,
                "dimensions": list(metric.dimensions), "filters": list(metric.filters),
                **({"requires": list(metric.requires)} if metric.requires else {}),
            }
            for metric in (model.metrics[name] for name in names)
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sha256", action="store_true", help="print only the SHA-256 of the file")
    args = parser.parse_args(argv)
    try:
        model = load()
    except SemanticError as err:
        print(f"invalid: {err}", file=sys.stderr)
        return 1
    if args.sha256:
        print(model.sha256)
        return 0
    print(f"sha256 {model.sha256}")
    print(f"{len(model.datasets)} datasets, {len(model.dimensions)} dimensions, "
          f"{len(model.metric_names('public'))} public and {len(model.metric_names('internal'))} internal metrics")
    return 0


if __name__ == "__main__":
    sys.exit(main())
