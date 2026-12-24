"""The guard of run_sql: one SELECT over the serving tables, or a refusal (Brief 14, arm F; PLAN.md section 6).

    check(model, text) -> Checked(sql, limit, tables)     or raises Refused(code)

THE GUARD IS NOT THE BOUNDARY. The boundary is the IAM role, which can read rl_serve and the prefix serve/ only, and
the workgroup's scan limit. The guard keeps a statement inside what the evaluation wants to compare and stops mistakes
early. A hole in it must not open any data that the role cannot read anyway.

Checked.sql is generated from the checked tree. The caller's text never reaches Athena, so neither do its comments
and its spelling.

Refuse by default. ALLOWED lists the node types a statement may hold and, for each, the arguments that may be
set. A type or an argument that is not in it is refused, also one that a later sqlglot adds: SELECT INTO, time travel
(FOR TIMESTAMP AS OF), TABLESAMPLE, LATERAL, UNNEST, GROUP BY ALL and every function without an entry need no
rule of their own. Types are compared exactly, so a subclass of an allowed type is not allowed.

After the list, the rules it cannot carry:
  names     every identifier is letters, digits and underscores. That refuses metadata tables ("srv_x$snapshots") and
            metadata columns ("$path", which would show the bucket's name and in it the account ID). Names are
            lower-cased, as Athena reads them.
  tables    a table is a serving table of the semantic file (alone or with rl_serve in front, no catalog) or a CTE
            of this statement. A serving table is written back with its database. A CTE may not take the name of a
            serving table or of another CTE, so a name means one thing. WITH stands only at the start of the statement,
            and a CTE may read only the CTEs before it: any other name would be a real table to Athena.
  columns   a column is a serving column of the semantic file or an alias of the statement. This is membership, not
            scope: Athena's EXPLAIN finds a column that belongs to another table.
  data      every SELECT has a FROM and returns at least one value that comes from a serving table: a column, * or
            COUNT. A constant would get an evidence ID that nothing stands behind. The SELECT of an EXISTS is exempt.
            An alias of a constant is not data, also when it has the name of a serving column.
  joins     inner, left, right or full, with USING, or with ON where one AND-part is <a>.<x> = <b>.<y>: both columns
            qualified and from the data, one of the joined relation and one of an earlier one. A comma, CROSS, NATURAL,
            ON true and a condition under OR are refused as cross_join.
  limit     every LIMIT is a whole number from 1 to limits.max_rows. Without one on the outer SELECT, max_rows is
            added. A larger one is refused, as in query_metric, and not lowered in silence. No OFFSET, no FETCH.
  size      MAX_CHARS, MAX_NODES, MAX_RELATIONS and MAX_COLUMNS, with one * per SELECT. Before parsing, the tokens
            are read once: sqlglot tries a type name with a bracket, a [ and a JOIN in two ways each, so every level
            of nesting doubles its work and 140 characters would keep the function busy until its timeout.

UNION, INTERSECT and EXCEPT are refused ("one SELECT", brief). Subqueries and CTEs are allowed, not recursive ones.

The text is read with sqlglot's `trino` dialect and not with `athena`: Athena runs a SELECT on its Trino engine, and
the athena reader also takes Hive's DDL. A backslash or a character outside printable ASCII is refused before parsing:
no value of the data has one, and escapes are where dialects differ. At the end the generated text is parsed and
checked again and must come out the same.

Known gaps. gateway/tests/test_sql_guard.py holds a statement for each that passes, so a change shows:
  1. A join on equal columns with few values (drill = drill) returns nearly every pair. The scan limit counts the bytes
     read and not the pairs; only the 20-second limit of the function and MAX_RELATIONS bound the work. A correlated
     EXISTS with nothing but an inequality compares all pairs too.
  2. A number can still be invented with arithmetic on data: 42 + 0 * COUNT(*).
  3. No time range is required, as query_metric does. A scan of the large table is the workgroup's to stop.
  4. LIMIT without ORDER BY returns any rows, so the same statement may answer differently.
  5. Every serving column is readable, also those only an internal metric uses, and rows with synthetic = true are not
     left out. The caller has to know what the semantic file knows; that is what arm F measures.
  6. An alias makes its name known in the whole statement, so SELECT x, drill AS x passes for any x. If a serving table
     had a column that the semantic file does not name, this would show it. The dbt models have none, and their
     tests refuse one (brief-11/dbt/models/serve/).
Also: sqlglot is not Athena's parser. The second pass checks that sqlglot reads its own text the same way, not that
Athena does.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.parser import Parser
from sqlglot.tokens import TokenType

from semantic.model import Model

READ, WRITE = "trino", "athena"
# sqlglot warns about a statement it does not know and quotes it. The caller's text must not get into the log.
logging.getLogger("sqlglot").setLevel(logging.CRITICAL)
MAX_CHARS = 4_000
MAX_NODES = 600
MAX_RELATIONS = 8  # tables, CTE references and subqueries in FROM, together
MAX_COLUMNS = 50  # items of one SELECT list

CODES = frozenset({
    "bad_sql",                # it does not parse (also when nested too deep), or holds a backslash or a character outside ASCII
    "too_complex",            # too long, or too many nodes, relations or columns, or nested in a way that is slow to parse
    "multiple_statements",
    "not_a_select",
    "set_operation",          # UNION, INTERSECT, EXCEPT
    "construct_not_allowed",  # a node type or an argument without an entry in ALLOWED
    "function_not_allowed",   # detail: functions
    "bad_name",               # an identifier with another character, or a CTE name that is taken
    "unknown_table",          # detail: tables
    "unknown_column",         # detail: columns
    "no_data",                # a SELECT without FROM, or one that returns constants only
    "cross_join",
    "bad_limit",              # detail: max_rows (the compiler's code for the same thing)
    "offset_not_allowed",
})

TEXT = re.compile(r"[\t\n\r\x20-\x5b\x5d-\x7e]*")  # printable ASCII without the backslash
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")

UNITS = frozenset({"DAY", "WEEK", "MONTH", "QUARTER", "YEAR"})
TYPES = frozenset({exp.DType.DATE, exp.DType.DOUBLE, exp.DType.BIGINT, exp.DType.INT, exp.DType.DECIMAL,
                   exp.DType.VARCHAR, exp.DType.BOOLEAN})
JOIN_KINDS = frozenset({("", ""), ("", "INNER"), ("LEFT", ""), ("LEFT", "OUTER"), ("RIGHT", ""), ("RIGHT", "OUTER"),
                        ("FULL", ""), ("FULL", "OUTER")})

# The functions a caller may use, by their Athena names. The nodes sqlglot reads them into are in ALLOWED.
FUNCTIONS = ("ABS", "APPROX_PERCENTILE", "AVG", "CAST", "COALESCE", "COUNT", "COUNT_IF", "DATE_ADD", "DATE_DIFF", "DATE_TRUNC",
             "DENSE_RANK", "EXTRACT", "IF", "LAG", "LEAD", "MAX", "MAX_BY", "MIN", "MIN_BY", "NULLIF", "RANK", "ROUND",
             "ROW_NUMBER", "SUM", "TRY_CAST")

_BINARY = "this expression"
ALLOWED: dict[type, frozenset[str]] = {kind: frozenset(names.split()) for kind, names in {
    # the statement
    exp.Select: "with_ expressions distinct from_ joins where group having order limit",
    exp.With: "expressions",
    exp.CTE: "this alias",
    exp.Subquery: "this alias",
    exp.From: "this",
    exp.Table: "this db catalog alias",  # a catalog is refused in _check_tables, as an unknown table
    exp.TableAlias: "this",
    exp.Join: "this side kind on using",
    exp.Where: "this",
    exp.Group: "expressions",
    exp.Having: "this",
    exp.Order: "expressions",
    exp.Ordered: "this desc nulls_first",
    exp.Limit: "expression",
    exp.Distinct: "expressions",
    # names and values
    exp.Alias: "this alias",
    exp.Column: "this table db",
    exp.Identifier: "this quoted",
    exp.Star: "",
    exp.Literal: "this is_string",
    exp.Boolean: "this",
    exp.Null: "",
    exp.Var: "this",
    exp.Interval: "this unit",
    exp.DataType: "this expressions nested",
    exp.DataTypeParam: "this",
    # conditions and arithmetic
    exp.Paren: "this", exp.And: _BINARY, exp.Or: _BINARY, exp.Not: "this",
    exp.EQ: _BINARY, exp.NEQ: _BINARY, exp.GT: _BINARY, exp.GTE: _BINARY, exp.LT: _BINARY, exp.LTE: _BINARY,
    exp.Is: _BINARY, exp.Between: "this low high", exp.In: "this expressions query", exp.Exists: "this", exp.Like: _BINARY,
    exp.Add: _BINARY, exp.Sub: _BINARY, exp.Mul: _BINARY, exp.Div: "this expression typed safe", exp.Mod: _BINARY, exp.Neg: "this",
    exp.Case: "this ifs default", exp.If: "this true false",
    # aggregates and windows
    exp.Count: "this big_int", exp.CountIf: "this", exp.Sum: "this", exp.Avg: "this", exp.Min: "this", exp.Max: "this",
    exp.ArgMin: _BINARY, exp.ArgMax: _BINARY, exp.ApproxQuantile: "this quantile",
    exp.Filter: _BINARY, exp.Window: "this partition_by order over",
    exp.RowNumber: "", exp.Rank: "", exp.DenseRank: "", exp.Lag: "this offset", exp.Lead: "this offset",
    # other functions
    exp.Abs: "this", exp.Round: "this decimals", exp.Coalesce: "this expressions", exp.Nullif: _BINARY,
    exp.Cast: "this to", exp.TryCast: "this to safe",
    exp.TimestampTrunc: "this unit input_type_preserved", exp.DateTrunc: "this unit input_type_preserved",
    exp.DateAdd: "this expression unit", exp.DateDiff: "this expression unit", exp.Extract: "this expression",
}.items()}


class Refused(Exception):
    """The statement is not one the tool runs."""

    def __init__(self, code: str, detail: dict | None = None):
        if code not in CODES:
            raise ValueError(f"unknown refusal code: {code!r}")
        super().__init__(code)
        self.code = code
        self.detail = detail or {}


@dataclass(frozen=True)
class Checked:
    sql: str  # generated from the checked tree
    limit: int  # of the outer SELECT
    tables: tuple[str, ...]  # the serving tables it reads, sorted


def check(model: Model, text: str) -> Checked:
    if len(text) > MAX_CHARS:
        raise Refused("too_complex")
    if not TEXT.fullmatch(text):
        raise Refused("bad_sql")
    try:
        first = _check_text(model, text)
        second = _check_text(model, first.sql)
    except RecursionError:
        raise Refused("too_complex") from None
    if second != first:  # the generated text means something else to the reader than the tree it came from
        raise Refused("bad_sql")
    return first


def _check_text(model: Model, text: str) -> Checked:
    tree = _parse(text)
    _check_nodes(tree)
    for identifier in tree.find_all(exp.Identifier):
        identifier.set("this", identifier.name.lower())
    tables = _check_tables(tree, model)
    _check_columns(tree, model)
    data = _data_names(tree, _serving_columns(model))
    for select in tree.find_all(exp.Select):
        if type(select.parent) is not exp.Exists and not any(_reads_data(item, data) for item in select.expressions):
            raise Refused("no_data")
        _check_joins(select, data)
    limit = _check_limits(tree, model.limits.max_rows)
    return Checked(tree.sql(dialect=WRITE, identify=True, comments=False), limit, tables)


def _check_tokens(tokens: list) -> None:
    """Refuse what makes the parser's work grow exponentially (module docstring, size)."""
    brackets: list[bool] = []  # of each open bracket: is it one the parser tries twice?
    joins = 0
    for before, token in zip([None, *tokens], tokens):
        kind = token.token_type
        if kind in (TokenType.L_PAREN, TokenType.L_BRACKET):
            twice = kind is TokenType.L_BRACKET or (before is not None and before.token_type in Parser.TYPE_TOKENS)
            if twice and any(brackets):
                raise Refused("too_complex")
            brackets.append(twice)
        elif kind in (TokenType.R_PAREN, TokenType.R_BRACKET):
            if brackets:
                brackets.pop()
        elif kind is TokenType.JOIN:
            joins += 1
            if joins >= MAX_RELATIONS:
                raise Refused("too_complex")


def _parse(text: str) -> exp.Select:
    try:
        _check_tokens(sqlglot.tokenize(text, read=READ))
        statements = sqlglot.parse(text, read=READ)
    except (Refused, RecursionError):
        raise
    except Exception:  # noqa: BLE001 - sqlglot has bugs that raise ValueError or AttributeError; its messages quote the text
        raise Refused("bad_sql") from None
    if len(statements) > 1:
        raise Refused("multiple_statements")
    tree = statements[0] if statements else None
    if tree is None:
        raise Refused("bad_sql")
    if isinstance(tree, exp.SetOperation):
        raise Refused("set_operation")
    if type(tree) is not exp.Select:
        raise Refused("not_a_select")
    return tree


def _check_nodes(tree: exp.Select) -> None:
    """Every node has an allowed type and only allowed arguments."""
    for count, node in enumerate(tree.walk(), start=1):
        if count > MAX_NODES:
            raise Refused("too_complex")
        allowed = ALLOWED.get(type(node))
        if allowed is None:
            raise _refused_type(node)
        for name, value in node.args.items():
            if name in allowed or value is None or value is False or value == []:
                continue
            if name == "offset":
                raise Refused("offset_not_allowed")
            if type(node) is exp.Join and name == "method":  # NATURAL
                raise Refused("cross_join")
            raise Refused("bad_limit" if name == "limit_options" else "construct_not_allowed")
        if type(node) is exp.Identifier and not NAME.fullmatch(node.name):
            raise Refused("bad_name")
        if type(node) is exp.DataType and node.this not in TYPES:
            raise Refused("construct_not_allowed")
        if type(node) is exp.Var and node.name.upper() not in UNITS and type(node.parent) is not exp.Limit:
            raise Refused("construct_not_allowed")
        if type(node) in (exp.Subquery, exp.CTE, exp.Exists) and type(node.this) not in (exp.Select, exp.Subquery):
            raise _refused_type(node.this)  # a join in parentheses, for example
        if type(node) is exp.Select:
            if node.args.get("from_") is None:
                raise Refused("no_data")
            if len(node.expressions) > MAX_COLUMNS or sum(item.is_star for item in node.expressions if type(item) in (exp.Star, exp.Column)) > 1:
                raise Refused("too_complex")


def _refused_type(node: exp.Expression) -> Refused:
    if isinstance(node, exp.SetOperation):
        return Refused("set_operation")
    if isinstance(node, exp.Offset):
        return Refused("offset_not_allowed")
    if isinstance(node, (exp.Fetch, exp.LimitOptions)):
        return Refused("bad_limit")
    if isinstance(node, exp.Func):
        return Refused("function_not_allowed", {"functions": list(FUNCTIONS)})
    return Refused("construct_not_allowed")


def _check_tables(tree: exp.Select, model: Model) -> tuple[str, ...]:
    """Every table is a serving table or a CTE; a serving table gets its database. Returns the serving tables."""
    serving = _serving_tables(model)
    if any(node.parent is not tree for node in tree.find_all(exp.With)):
        raise Refused("construct_not_allowed")
    ctes = [cte.alias for cte in tree.find_all(exp.CTE)]
    if len(set(ctes)) != len(ctes) or serving & set(ctes):
        raise Refused("bad_name")
    tables = list(tree.find_all(exp.Table))
    derived = [subquery for subquery in tree.find_all(exp.Subquery) if type(subquery.parent) in (exp.From, exp.Join)]
    if len(tables) + len(derived) > MAX_RELATIONS:
        raise Refused("too_complex")
    read = set()
    for table in tables:
        # A CTE sees only those before it. Athena reads any other name, its own included, as a table of rl_serve.
        inside = table.find_ancestor(exp.CTE)
        visible = ctes[:ctes.index(inside.alias)] if inside else ctes
        if not table.db and not table.catalog and table.name in visible:
            continue
        if table.catalog or table.db not in ("", model.database) or table.name not in serving:
            raise Refused("unknown_table", {"tables": sorted(serving)})
        table.set("db", exp.to_identifier(model.database, quoted=True))
        read.add(table.name)
    return tuple(sorted(read))


def _serving_tables(model: Model) -> set[str]:
    return {dataset.table for dataset in model.datasets.values()}


def _serving_columns(model: Model) -> set[str]:
    return {column for dataset in model.datasets.values() for column in dataset.columns}


def _check_columns(tree: exp.Select, model: Model) -> None:
    serving = _serving_columns(model)
    known = serving | {alias.alias for alias in tree.find_all(exp.Alias)}
    names = []
    for column in tree.find_all(exp.Column):
        if column.db and column.db != model.database:
            raise Refused("unknown_table", {"tables": sorted(_serving_tables(model))})
        if type(column.this) is not exp.Star:
            names.append(column.name)
    for join in tree.find_all(exp.Join):
        names += [name.name for name in join.args.get("using") or ()]
    if not set(names) <= known:
        raise Refused("unknown_column", {"columns": sorted(serving)})


def _data_names(tree: exp.Select, serving: set[str]) -> set[str]:
    """The column names that carry a value of a serving table. An alias of a constant does not, and neither does an
    alias of such an alias, so names are taken away until nothing changes."""
    aliases = list(tree.find_all(exp.Alias))
    names = serving | {alias.alias for alias in aliases}
    while True:
        constant = {alias.alias for alias in aliases if alias.alias in names and not _reads_data(alias.this, names)}
        if not constant:
            return names
        names -= constant


def _reads_data(expression: exp.Expression, names: set[str]) -> bool:
    for node in expression.walk():
        if type(node) in (exp.Star, exp.Count) or (type(node) is exp.Column and node.name in names):
            return True
    return False


def _check_joins(select: exp.Select, data: set[str]) -> None:
    """Each join ties the joined relation to an earlier one by equal columns."""
    earlier = {select.args["from_"].this.alias_or_name}
    for join in select.args.get("joins") or ():
        joined = join.this.alias_or_name
        using, condition = join.args.get("using"), join.args.get("on")
        if (join.side.upper(), join.kind.upper()) not in JOIN_KINDS or bool(using) == bool(condition):
            raise Refused("cross_join")
        if using:
            tied = any(name.name in data for name in using)
        else:
            tied = any(_ties(part, joined, earlier, data) for part in _and_parts(condition))
        if not tied:
            raise Refused("cross_join")
        earlier.add(joined)


def _and_parts(condition: exp.Expression) -> list[exp.Expression]:
    parts, stack = [], [condition]
    while stack:
        node = stack.pop()
        if type(node) is exp.Paren:
            stack.append(node.this)
        elif type(node) is exp.And:
            stack += [node.this, node.expression]
        else:
            parts.append(node)
    return parts


def _ties(part: exp.Expression, joined: str, earlier: set[str], data: set[str]) -> bool:
    if type(part) is not exp.EQ or type(part.this) is not exp.Column or type(part.expression) is not exp.Column:
        return False
    if part.this.name not in data or part.expression.name not in data:
        return False
    left, right = part.this.table, part.expression.table
    return bool(joined and left and right) and left != right and ((left == joined and right in earlier) or (right == joined and left in earlier))


def _check_limits(tree: exp.Select, max_rows: int) -> int:
    """The limit of the outer SELECT, which gets one if it has none."""
    for limit in tree.find_all(exp.Limit):
        value = limit.expression
        digits = value.name if type(value) is exp.Literal and not value.is_string else ""
        if not (digits.isdigit() and len(digits) <= 9 and 1 <= int(digits) <= max_rows):
            raise Refused("bad_limit", {"max_rows": max_rows})
    if tree.args.get("limit") is None:
        tree.limit(max_rows, copy=False)
    return int(tree.args["limit"].expression.name)
