"""Lambda rl-data-fn-validate: reads one landed object, judges it, and renders the SQL of the machines.

Three actions, called by the state machines in ``infra/12-ingest/``:

* ``register`` gets the fields of the S3 event and answers ``{"batch": {...}}``: the parts of the key,
  the hash and the numbers of the object, and the times of the lock. Raw values; the renderer quotes
  them. Nothing is judged here, but a key of another layout is refused.
* ``validate`` gets that ``batch`` and answers ``{"validation": {"ok", "failures", "failure_count"}}``.
  The rules are in ``validator.py``. A bad batch is an answer, not an error.
* ``render`` gets ``kind`` or ``set`` with the values of the state and answers ``{"sql": ...}``: one
  text, or a map of them. ``ops/render_sql.py`` does the work.

An error stops the execution. Its message names the field and never the value, because it ends up in the
log and in the execution history. Nothing here names a fault class: only the diagnoser does.

Python 3.12, PyYAML and jsonschema. boto3 comes from the Lambda runtime and is imported when an object is
read, so the tests need no AWS SDK.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote

from lambdas.validate.validator import Contracts, load_contracts, moment, split_lines, survey, validate
from ops.render_check import RenderError, load_limits
from ops.render_sql import _PATTERNS, KINDS, LOCK_SECONDS, SETS, render, render_set

# Brief 11's contracts, copied next to ops/ and checks/ when the package is built.
CONTRACTS_DIR = Path(__file__).resolve().parents[2] / "contracts"
CHUNK_BYTES = 1024 * 1024

# The renderer's own allow lists: what Register lets through must not fail later in a statement.
PATTERNS = {**_PATTERNS, "bucket": re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")}

# render_sql.py quotes the refused value between a first word and one of these endings.
_REFUSED = re.compile(r"(\w+) .* (is not (?:a valid \w+|a non-negative integer|the key of this batch|one of [\w, ]+))", re.S)
_COMMENT_LINE = re.compile(r"^[ \t]*--.*(?:\n|\Z)", re.M)


class InputError(ValueError):
    """The input cannot be used. The message names the field, never its value."""


class ObjectReadError(RuntimeError):
    """The object could not be read as registered. Another try may help."""


# --- values -----------------------------------------------------------------------------------

def _text(section: dict, name: str, kind: str, where: str = "") -> str:
    value = section.get(name)
    if not isinstance(value, str) or not value.isascii() or not PATTERNS[kind].fullmatch(value):
        raise InputError(f"{where}{name}: not a valid {kind}")
    return value


def _count(section: dict, name: str, where: str = "") -> int:
    value = section.get(name)
    if type(value) is not int or value < 0:
        raise InputError(f"{where}{name}: not a count")
    return value


def parse_key(key: Any, layout: str, where: str = "key") -> dict[str, str]:
    """source, dt and batch_id of an object key. ``layout`` is landing_key_pattern of limits.yaml."""
    expected, found = layout.split("/"), key.split("/") if isinstance(key, str) else []
    if len(expected) != len(found):
        raise InputError(f"{where}: not the landing layout")
    parts = {}
    for want, got in zip(expected, found):
        name, _, value = want.partition("=")
        if value in ("*", "{source}") and got.startswith(f"{name}="):
            parts[name] = got.removeprefix(f"{name}=")
        elif want != got:
            raise InputError(f"{where}: not the landing layout")
    batch = {"source": _text(parts, "source", "source", f"{where}."), "dt": _text(parts, "dt", "dt", f"{where}."),
             "batch_id": _text(parts, "batch", "batch_id", f"{where}.")}
    if moment(f"{batch['dt']}T00:00:00Z") is None:
        raise InputError(f"{where}.dt: not a day")
    return batch


# --- files of the package and the object ------------------------------------------------------

@functools.cache
def _limits() -> dict:
    return load_limits()


@functools.cache
def _contracts(folder: Path) -> Contracts:
    return load_contracts(folder)


def _now() -> int:
    return int(time.time())


def _s3():
    import boto3  # not at the top: neither the tests nor a render call need it
    return boto3.client("s3")


class _Object:
    """One version of one object, read once in pieces. Hash and length are complete after the last one."""

    def __init__(self, bucket: str, key: str, version_id: str):
        self.address = {"Bucket": bucket, "Key": key, "VersionId": version_id}
        self.digest, self.length = hashlib.sha256(), 0

    def chunks(self) -> Iterator[bytes]:
        try:
            body = _s3().get_object(**self.address)["Body"]
            while chunk := body.read(CHUNK_BYTES):
                self.digest.update(chunk)
                self.length += len(chunk)
                yield chunk
        except Exception as exc:
            # The SDK's message can carry the key and the ARN of the role; its code cannot.
            answer = getattr(exc, "response", None)
            code = answer.get("Error", {}).get("Code") if isinstance(answer, dict) else None
            raise ObjectReadError(f"object: not readable ({code or type(exc).__name__})") from None


# --- actions ----------------------------------------------------------------------------------

def _log(action: str, **numbers: Any) -> None:
    """Ids, counts and rule names. Field names and samples stay out of the log."""
    print(json.dumps({"action": action, **numbers}))


def register(event: dict) -> dict:
    limits = _limits()
    ids = parse_key(event.get("key"), limits["landing_key_pattern"])
    key, bucket = event["key"], _text(event, "bucket", "bucket")
    version_id = _text(event, "version_id", "version_id")
    execution_name = _text(event, "execution_name", "execution_name")
    size = _count(event, "size")
    if moment(event.get("event_time")) is None:
        raise InputError("event_time: not a time in UTC")

    source = _Object(bucket, key, version_id)
    # Such an object is refused for its size alone, so its lines are only counted.
    numbers = survey(split_lines(source.chunks()), read_times=size <= limits["max_object_bytes"])
    if source.length != size:
        raise ObjectReadError("size: the object that was read has another length")

    now = _now()
    batch = {
        **ids, "bucket": bucket, "s3_key": key, "version_id": version_id,
        "object_sha256": source.digest.hexdigest(), "bytes": source.length, **numbers,
        "execution_name": execution_name, "landed_at": event["event_time"],
        "quarantine_key": f"quarantine/{key.partition('/')[2]}",
        # CopyObject takes this as part of a URL, and a version ID may contain a plus sign.
        "copy_source": f"{bucket}/{key}?versionId={quote(version_id, safe='')}",
        # Text, because DynamoDB takes numbers as text.
        "now_epoch": str(now), "lock_expires_at": str(now + LOCK_SECONDS),
    }
    _log("register", batch_id=batch["batch_id"], source=batch["source"], bytes=batch["bytes"], row_count=batch["row_count"])
    return {"batch": batch}


def validate_object(event: dict) -> dict:
    limits = _limits()
    given = event.get("batch")
    if not isinstance(given, dict):
        raise InputError("batch: not an object")
    ids = parse_key(given.get("s3_key"), limits["landing_key_pattern"], "batch.s3_key")
    for name, value in ids.items():
        if given.get(name) != value:
            raise InputError(f"batch.{name}: not the one of the key")
    registered = _text(given, "object_sha256", "sha256", "batch.")
    batch = {**ids, "bytes": _count(given, "bytes", "batch.")}
    source = _Object(_text(given, "bucket", "bucket", "batch."), given["s3_key"], _text(given, "version_id", "version_id", "batch."))

    result = validate(split_lines(source.chunks()), batch, limits, _contracts(CONTRACTS_DIR))
    if batch["bytes"] <= limits["max_object_bytes"] and source.digest.hexdigest() != registered:
        raise ObjectReadError("batch.object_sha256: the object that was read is not the registered one")
    _log("validate", batch_id=batch["batch_id"], source=batch["source"], ok=result["ok"],
         failure_count=result["failure_count"], rules=sorted({f["rule"] for f in result["failures"]}))
    return {"validation": result}


def _without_comments(sql: Any) -> Any:
    """The comments of checks/*.sql name fault classes, and the statements are in the execution history
    before the diagnoser ran. No text in a statement has a line break, so only comments are hit."""
    if isinstance(sql, dict):
        return {name: value if name == "check" else _without_comments(value) for name, value in sql.items()}
    if isinstance(sql, list):
        return [_without_comments(item) for item in sql]
    return _COMMENT_LINE.sub("", sql)


def _without_value(message: str) -> str:
    if refused := _REFUSED.fullmatch(message):
        return " ".join(refused.groups())
    # Its other messages are fixed texts, a few with numbers or with a quoted name.
    return "a value cannot be used" if re.search(r"[0-9'\"]", message) else message


def render_statements(event: dict) -> dict:
    if ("kind" in event) == ("set" in event):
        raise InputError("event: exactly one of kind and set is expected")
    what = "kind" if "kind" in event else "set"
    name = event[what]
    if not isinstance(name, str) or name not in (KINDS if what == "kind" else SETS):
        raise InputError(f"{what}: unknown")
    try:
        sql = render(name, event) if what == "kind" else render_set(name, event)
    except RenderError as exc:
        raise InputError(f"{what} {name}: {_without_value(str(exc))}") from None
    _log("render", **{what: name})
    return {"sql": _without_comments(sql)}


ACTIONS = {"register": register, "validate": validate_object, "render": render_statements}


def handler(event: Any, context: Any = None) -> dict:
    if not isinstance(event, dict):
        raise InputError("event: not an object")
    action = event.get("action")
    if not isinstance(action, str) or action not in ACTIONS:
        raise InputError(f"action: not one of {', '.join(ACTIONS)}")
    return ACTIONS[action](event)
