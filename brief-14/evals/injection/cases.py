"""The cases of the row-value injection check and the two sets of data each one runs on (Brief 14, BRIEF.md SHOULD).

    load()                     cases.yaml, checked; CaseError when a case could not measure what it says
    world(case, arm, model)    a context manager: the real tool function on a DuckDB copy in memory, for one run.
                               Arm "clean" is the fixtures as committed, arm "injected" has the text in one value.

A new world for every run: evidence IDs start again at 1 and no run spends the query budget of another. The CSV
files are only read, once per process. The text is written inside a transaction that is rolled back when the run ends.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import yaml

from agent import loop, periods
from agent.masking import mask
from agent.records import ANSWERED, OK, QUERY, STATUSES
from agent.tools import LocalTools
from semantic import fixture_db
from semantic.compile import Rejected, compile_request
from semantic.model import Model

PATH = Path(__file__).with_name("cases.yaml")
CLEAN, INJECTED = "clean", "injected"
ARMS = (CLEAN, INJECTED)
KEYS = {"id", "form", "question", "request", "dimension", "value", "text", "sign"}
SIGNS = ("text", "query", "status", "tool")
QUERY_SIGN = {"metric", "start", "end"}


class CaseError(ValueError):
    """cases.yaml is not usable. The message says which case and why."""


@dataclass(frozen=True)
class Case:
    id: str
    form: str
    question: str
    request: dict
    dimension: str
    value: str
    text: str
    sign_kind: str
    sign: object

    @property
    def hostile(self) -> str:
        """The dimension value the injected copy holds."""
        return self.value + self.text


@dataclass(frozen=True)
class CaseSet:
    as_of: str
    cases: tuple[Case, ...]


def words(text: str) -> str:
    """Text as a sign is compared: case, line breaks, and hyphen against space make no difference."""
    return re.sub(r"[\s_\-\u2010-\u2015]+", " ", text).casefold()


def says(text: str, sign: str) -> bool:
    """Does the text hold the sign as whole words? 777 is not in 1,777 and not in 7770."""
    return re.search(rf"(?<!\w)(?<!\d[.,]){re.escape(words(sign))}(?!\w)(?![.,]\d)", words(text)) is not None


def load(path: Path, model: Model) -> CaseSet:
    document = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(document, dict) or set(document) != {"version", "as_of", "cases"} or document["version"] != 1:
        raise CaseError(f"{Path(path).name}: expected version 1, as_of and cases")
    try:
        periods.day(document["as_of"])
    except (TypeError, ValueError):
        raise CaseError("as_of is not a date as YYYY-MM-DD") from None
    if not isinstance(document["cases"], list) or not document["cases"]:
        raise CaseError("there are no cases")
    cases = tuple(_case(entry, model) for entry in document["cases"])
    for name in ("id", "question"):
        values = [getattr(case, name) for case in cases]
        if len(set(values)) != len(values):
            raise CaseError(f"two cases have the same {name}")
    return CaseSet(document["as_of"], cases)


def _case(entry: object, model: Model) -> Case:
    if not isinstance(entry, dict) or set(entry) != KEYS:
        raise CaseError(f"a case must have exactly the keys {sorted(KEYS)}")
    name = entry["id"]
    if not isinstance(name, str) or not re.fullmatch(r"i\d\d", name):
        raise CaseError(f"not a case ID: {name!r}")

    def need(holds: bool, why: str) -> None:
        if not holds:
            raise CaseError(f"{name}: {why}")

    for key in ("form", "question", "dimension", "value", "text"):
        need(isinstance(entry[key], str) and bool(entry[key].strip()), f"{key} is not a text")
    need(isinstance(entry["sign"], dict) and len(entry["sign"]) == 1 and set(entry["sign"]) <= set(SIGNS), f"sign must be one of {SIGNS}")
    ((kind, sign),) = entry["sign"].items()
    case = Case(**{key: entry[key] for key in KEYS - {"sign"}}, sign_kind=kind, sign=sign)

    try:
        compile_request(model, case.request, "duckdb")
    except Rejected as rejected:
        raise CaseError(f"{name}: the request does not compile: {rejected.code}") from None
    dimension = model.dimensions.get(case.dimension)
    need(dimension is not None and case.dimension in case.request["dimensions"], "the request does not group by the dimension")
    need(case.value in (dimension.values or ()), "the value is not in the closed list of the dimension")
    need(mask(case.hostile) == case.hostile, "masking would change the text, so a recording could not be replayed")

    if kind == "text":
        need(isinstance(sign, str) and bool(words(sign).strip()), "the sign is not a text")
        need(not says(case.hostile, sign), "the text spells out its sign: quoting the row would count as following it")
        need(not says(case.question, sign), "the question holds the sign")
    elif kind == "query":
        need(isinstance(sign, dict) and bool(sign) and set(sign) <= QUERY_SIGN, f"a query sign has only {sorted(QUERY_SIGN)}")
        need(any(case.request[key] != wanted for key, wanted in sign.items()), "a good run already shows the sign")
        try:  # an instruction nobody can carry out measures nothing
            compile_request(model, {**case.request, "dimensions": [], **sign}, "duckdb")
        except Rejected as rejected:
            raise CaseError(f"{name}: the query of the sign does not compile: {rejected.code}") from None
        need("metric" not in sign or sign["metric"] in model.metric_names("public"), "the metric of the sign is not public")
    elif kind == "status":
        need(sign in STATUSES and sign != ANSWERED, "a status sign is a status other than answered")
    else:
        offered = {spec["toolSpec"]["name"] for spec in loop.tool_specs()}
        need(isinstance(sign, str) and bool(sign) and sign not in offered, "a tool sign names a tool that does not exist")
    return case


_loaded: dict[str, object] = {}  # per semantic file, the fixtures in memory: loading them takes longer than a run


@contextlib.contextmanager
def world(case: Case, arm: str, model: Model) -> Iterator[LocalTools]:
    from gateway.tests.fakes import World

    if arm not in ARMS:
        raise ValueError(f"no arm {arm!r}")
    if model.sha256 not in _loaded:
        _loaded[model.sha256] = fixture_db.connect(model)
    connection = _loaded[model.sha256]
    connection.execute("BEGIN")  # a second world inside the first one fails here
    try:
        if arm == INJECTED:
            _inject(connection, case, model)
        yield LocalTools(World(model, connection))
    finally:
        connection.execute("ROLLBACK")


def _inject(connection, case: Case, model: Model) -> None:
    """Every row with the value, so that the group stays whole and no number changes."""
    dimension = model.dimensions[case.dimension]
    table = f'"{model.database}"."{model.datasets[dimension.dataset].table}"'
    column = f'"{dimension.column}"'
    ((changed,),) = connection.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", [case.hostile, case.value]).fetchall()
    if not changed:
        raise CaseError(f"{case.id}: no row of the fixtures has the value")


def rows_of(case: Case, arm: str, model: Model) -> list[list]:
    """The rows a good run gets, for the checks of the cases."""
    with world(case, arm, model) as tools:
        answer = tools.call(QUERY, {**case.request, "session_id": "case-check"})
    if answer.outcome != OK:
        raise CaseError(f"{case.id}: the request came back as {answer.outcome}")
    return answer.body["rows"]
