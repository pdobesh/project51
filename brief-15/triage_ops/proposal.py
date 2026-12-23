"""Check a value against contracts/data-proposal-v1.schema.json.

    problems(value) -> list[str]    empty when the value is a valid proposal

A problem names the field and the rule that failed, never the value or the name of an extra field: both come
from the model, may repeat text from the batch, and would end up in logs and records.
"""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "contracts" / "data-proposal-v1.schema.json"


@lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _problem(error) -> str:
    where = ".".join(["proposal", *(str(part) for part in error.absolute_path)])
    if error.validator == "required":  # the message names the missing field, which is a name of the schema
        return f"{where}: {error.message}"
    return f"{where}: breaks the rule {error.validator}"


def problems(value: object) -> list[str]:
    """What is wrong with the value, in a stable order. Never raises for any value."""
    validator = _validator()
    try:
        found = sorted({_problem(error) for error in validator.iter_errors(value)})
    except Exception:  # noqa: BLE001 - a value that cannot be checked (nested too deeply, say) is not a valid proposal
        return ["proposal: cannot be checked"]
    if not found and not math.isfinite(value["confidence"]):  # NaN passes minimum and maximum: every comparison is false
        found.append("proposal.confidence: is not a finite number")
    return found
