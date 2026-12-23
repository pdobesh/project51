"""The smallest snapshot from which EvidenceService can answer one call (docs/interfaces.md, section 8).

    partial(reader, contract, tool, arguments, *, as_of, window_seconds) -> dict

A task holds every section; a live call pays for each one with a query. So only the sections that this one answer
is made of are read. They come from the functions of triage_tools/assemble.py, as in the recorder, and the service
answers over both: a live answer is the answer that a task would give.

The reader calls, and nothing is read before the arguments are good:

    get_batch_summary    batch
    get_check_results    batch, validation, checks; fields only when a name is in doubt, see _trusted()
    get_schema_diff      batch, fields
    get_column_stats     batch, fields, and column when the contract has it
    get_recent_batches   recent

`columns` is also the list of trusted names (service.contract_columns). A column whose statistics are not needed is
there with an empty object: its name counts, and nobody asked for its numbers.
"""

from __future__ import annotations

from triage_tools import assemble, service, vocabulary
from triage_tools.assemble import Contract, Refused
from triage_tools.readers import Reader
from triage_tools.schema import DAYS_MAX


class NotFound(Exception):
    """The source of the rows has no such batch, or no batch of this source. A snapshot cannot say that: the
    service compares an argument with the batch of the snapshot, and here there is none. `code` is the answer."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def partial(reader: Reader, contract: Contract, tool: str, arguments: dict, *, as_of: str, window_seconds: int) -> dict:
    """The sections for this call. Raises NotFound, Refused (a row that is not as it should be) or ReaderError."""
    if service.EvidenceService({}).call(tool, arguments)["error"] != "unavailable":
        return {}  # an unknown tool or wrong arguments: the service says so over any snapshot, also over this one
    if tool == "get_recent_batches":
        return _recent(reader, arguments["source"], as_of, window_seconds)
    batch_id = arguments["batch_id"]
    rows = reader.batch(batch_id).rows if service.BATCH_ID.fullmatch(batch_id) else []
    if not rows:
        raise NotFound("unknown_batch")
    batch = assemble.batch_row(rows, batch_id)
    return {"batch": batch, **_SECTIONS[tool](reader, contract, batch, arguments)}


def _recent(reader: Reader, source: str, as_of: str, window_seconds: int) -> dict:
    """The whole window whatever `days` is: the last landing counts also when it is older (service._recent_batches)."""
    if source in vocabulary.ANSWER_SOURCES:
        raise Refused(["source: the events of this source name the class of every drill"])
    if not service.IDENTIFIER.fullmatch(source):
        raise NotFound("unknown_source")
    found = reader.recent({"source": source}, as_of, DAYS_MAX)
    batches = assemble.recent(found.rows, as_of)
    if not batches:
        raise NotFound("unknown_source")
    last = {"batch_id": batches[0]["batch_id"], "source": source, "landed_at": batches[0]["landed_at"]}
    return {"as_of": as_of, "batch": last, "recent": {"query_id": found.query_id, "window_seconds": window_seconds, "batches": batches}}


def _summary(reader: Reader, contract: Contract, batch: dict, arguments: dict) -> dict:
    return {}


def _checks(reader: Reader, contract: Contract, batch: dict, arguments: dict) -> dict:
    validation = assemble.validation(reader.validation(batch).rows)
    checks = assemble.checks(reader.checks(batch).rows, batch["batch_id"])
    named = [(row["event_type"], row["field"], row["count"]) for row in validation["failures"]]
    named += [(row["event_type"], row["column_name"], row["row_count"]) for row in checks]
    return {"validation": validation, "checks": checks, "columns": _trusted(reader, contract, batch, named)}


def _trusted(reader: Reader, contract: Contract, batch: dict, named: list[tuple[str | None, str | None, int]]) -> dict:
    """The trusted names for rows of (event type, field name, rows counted).

    A name is trusted when an event type of the batch has it. A row that counted rows of its event type shows that
    the type is in the batch, and that settles nearly every name. The query over the raw events of the batch is
    needed only for a name that belongs to an event type which no row names.
    """
    columns = contract.columns({event_type for event_type, _, rows in named if rows})
    elsewhere = {field for event in contract.events.values() for field in event["fields"]}
    if {field for _, field, _ in named} & elsewhere - set(columns):
        columns = contract.columns(set(assemble.fields_found(reader.fields(batch).rows)[1]))
    return _names(columns)


def _schema(reader: Reader, contract: Contract, batch: dict, arguments: dict) -> dict:
    fields = reader.fields(batch)
    in_batch, rows_of = assemble.fields_found(fields.rows)
    return {"schema_diff": {"query_id": fields.query_id, **assemble.schema_diff(contract, in_batch)},
            "columns": _names(contract.columns(set(rows_of)))}


def _column(reader: Reader, contract: Contract, batch: dict, arguments: dict) -> dict:
    """The event types come first: they decide which columns exist and over which rows this one is counted."""
    _, rows_of = assemble.fields_found(reader.fields(batch).rows)
    known, name = contract.columns(set(rows_of)), arguments["column"]
    columns = _names(known)
    if name in known:  # only a name of the contract gets into a query
        kind, owners = known[name]
        columns[name] = assemble.column(reader.column(batch, name, owners), name, kind, owners, rows_of)
    return {"columns": columns}


def _names(columns: dict) -> dict[str, dict]:
    return {name: {} for name in columns}


_SECTIONS = {"get_batch_summary": _summary, "get_check_results": _checks, "get_schema_diff": _schema, "get_column_stats": _column}
