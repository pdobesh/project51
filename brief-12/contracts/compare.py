"""Breaking changes between two versions of a data contract, from the view of a reader of the table.

Pure functions over the parsed YAML, so the offline tests can run them. contracts/check.py asks this module and
datacontract-cli, and a change that either of them calls breaking is breaking. This module exists for two reasons:
datacontract-cli needs an environment of its own, and it is not known to report a value that left a list.

Breaking: another id; a table or column removed or renamed; another type or physical name; a column no longer
required, no longer (or in another place) in the key, or with another pattern; a value removed from a list; a value
added to a closed list; a list removed or opened. A list is open when the severity of its rule is "warning".

Not breaking: a new column, table or list, a value added to an open list, and any change of text. So a changed meaning
or grain passes here, and a reviewer has to see it.
"""

from __future__ import annotations

import re
from typing import Any

VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def major(contract: Any) -> int | None:
    """The major version, None when the version is not MAJOR.MINOR.PATCH."""
    version = contract.get("version") if isinstance(contract, dict) else None
    match = VERSION.fullmatch(version) if isinstance(version, str) else None
    return int(match[1]) if match else None


def value_lists(column: dict) -> dict[str, tuple[list, bool]]:
    """Name of the rule -> (allowed values, is the list closed)."""
    return {rule["name"]: (rule["arguments"]["validValues"], rule.get("severity") != "warning")
            for rule in column.get("quality") or [] if rule.get("metric") == "invalidValues"}


def _by_name(items: list[dict] | None) -> dict[str, dict]:
    return {item["name"]: item for item in items or []}


def _column_changes(where: str, old: dict, new: dict) -> list[str]:
    out = [f"{where}: {key} changed from {old.get(key)} to {new.get(key)}"
           for key in ("logicalType", "physicalType", "physicalName") if old.get(key) != new.get(key)]
    if old.get("required") and not new.get("required"):
        out.append(f"{where}: can be null now")
    key_before, key_after = ((c.get("primaryKey", False), c.get("primaryKeyPosition")) for c in (old, new))
    if key_before != key_after:
        out.append(f"{where}: its place in the key changed")
    pattern_before, pattern_after = ((c.get("logicalTypeOptions") or {}).get("pattern") for c in (old, new))
    if pattern_before is not None and pattern_before != pattern_after:
        out.append(f"{where}: pattern changed from {pattern_before} to {pattern_after}")

    lists = value_lists(new)
    for name, (before, was_closed) in value_lists(old).items():
        if name not in lists:
            out.append(f"{where}: the list {name} is gone")
            continue
        after, is_closed = lists[name]
        out += [f"{where}: value {value} removed from {name}" for value in before if value not in after]
        if was_closed and not is_closed:
            out.append(f"{where}: the list {name} is open now")
        elif was_closed:
            out += [f"{where}: value {value} added to the closed list {name}" for value in after if value not in before]
    return out


def breaking_changes(old: dict, new: dict) -> list[str]:
    """One line per breaking change, [] when there is none."""
    out = [] if old.get("id") == new.get("id") else [f"id changed from {old.get('id')} to {new.get('id')}"]
    tables = _by_name(new.get("schema"))
    for name, before in _by_name(old.get("schema")).items():
        if name not in tables:
            out.append(f"table {name} removed")
            continue
        after = tables[name]
        out += [f"{name}: {key} changed from {before.get(key)} to {after.get(key)}"
                for key in ("physicalName", "physicalType") if before.get(key) != after.get(key)]
        columns = _by_name(after.get("properties"))
        for column, was in _by_name(before.get("properties")).items():
            if column in columns:
                out += _column_changes(f"{name}.{column}", was, columns[column])
            else:
                out.append(f"{name}.{column} removed")
    return out


def allowed(old: dict, new: dict, changes: list[str]) -> bool:
    """Breaking changes need a higher major version. A version that cannot be read allows nothing."""
    before, after = major(old), major(new)
    return not changes or (before is not None and after is not None and after > before)
