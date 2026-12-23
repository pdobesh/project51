#!/usr/bin/env python3
"""Upload one prepared batch to the raw bucket. The owner runs the live form (PLAN.md D16, D20).

    python tools/send_batch.py <folder> --bucket <name>                                # dry run
    python tools/send_batch.py <folder> --bucket <name> --operator-profile <profile>   # upload

The folder holds exactly two files: events.ndjson, which is the object byte for byte, and batch.json,
which says what it is. Without --operator-profile the tool checks the batch, prints what it would
send and creates no AWS client. With it, the session uses that profile and never AWS_PROFILE.

An existing key is never overwritten. A batch the EventBridge rule would not match is refused here,
because in the bucket it would start nothing and leave no record (PLAN.md D25). Faulty events are not
refused: finding them is the work of the pipeline.

Exit code: 0 sent or dry run, 1 refused or failed, 2 wrong command line.
"""

from __future__ import annotations

import argparse
import base64
import codecs
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import NamedTuple

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ops.events import object_sha256  # noqa: E402
from ops.render_check import load_limits  # noqa: E402

CATALOGUE = ROOT / "drills" / "data" / "catalogue.yaml"
REGION = "eu-north-1"
EVENTS, MANIFEST = "events.ndjson", "batch.json"

# Fields of batch.json. "drill" may be there too; it stays on this machine, so nothing reads it.
_TEXT = {"source": "[a-z][a-z0-9_]{0,63}", "dt": "[0-9]{4}-[0-9]{2}-[0-9]{2}", "batch_id": "[0-9a-f]{16}",
         "key": "(?s:.+)", "object_sha256": "[0-9a-f]{64}"}
_COUNTS = ("row_count", "bytes")
_LOCAL_ONLY = "drill"

_BUCKET = re.compile("[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
_ARN = re.compile(r"arn:[^\s\"'<>]+")  # as a whole: a session name in it can be a person's name
_ACCOUNT = re.compile("(?<![0-9])[0-9]{12}(?![0-9])")


class BatchError(Exception):
    """The batch must not be sent. ``reasons`` has one line for each thing that is wrong."""

    def __init__(self, reasons: list[str]):
        super().__init__("\n".join(reasons))
        self.reasons = reasons


class SendError(Exception):
    """The upload failed. The text is masked."""


@dataclass(frozen=True)
class Batch:
    """A checked batch. It holds the bytes that were checked, so a later change of the file cannot get in."""
    source: str
    dt: str
    batch_id: str
    key: str
    object_sha256: str
    row_count: int
    body: bytes = field(repr=False)


class Sent(NamedTuple):
    t_sent: str  # UTC, taken before the put; the format of drills/data/result.schema.json
    version_id: str | None  # None: the bucket is not versioned


def mask(text: str) -> str:
    return _ACCOUNT.sub("<account>", _ARN.sub("<arn>", " ".join(text.split())))


# --- checking ------------------------------------------------------------------------------------

def _show(value) -> str:
    """A value from the folder on one line, whatever is in it."""
    return json.dumps(value)[:120]


def _fault_classes() -> list[str]:
    catalogue = yaml.safe_load(CATALOGUE.read_text(encoding="utf-8"))
    return [*catalogue["classes"], *catalogue["foreign_classes"]]


def _read_manifest(path: Path) -> tuple[dict, list[str]]:
    """The fields that have the right form, and the reasons against the others."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        return {}, [f"{MANIFEST}: cannot be read as JSON ({type(err).__name__})"]
    if not isinstance(data, dict):
        return {}, [f"{MANIFEST}: not a JSON object"]

    reasons = []
    if type(data.get("schema")) is not int or data["schema"] != 1:
        reasons.append(f"schema: {_show(data.get('schema'))}, this tool reads schema 1")
    good = {}
    for name in (*_TEXT, *_COUNTS):
        value = data.get(name)
        if name in _TEXT:
            valid = isinstance(value, str) and re.fullmatch(_TEXT[name], value)
        else:
            valid = type(value) is int and value >= 0  # True is an int too
        if name not in data:
            reasons.append(f"{name}: missing in {MANIFEST}")
        elif not valid:
            reasons.append(f"{name}: {_show(value)} does not have the right form")
        else:
            good[name] = value
    reasons += [f"{_show(name)}: unknown field in {MANIFEST}"
                for name in sorted(data) if name not in (*_TEXT, *_COUNTS, "schema", _LOCAL_ONLY)]
    return good, reasons


def _check_key(meta: dict, limits: dict) -> list[str]:
    reasons = []
    if "dt" in meta:
        try:
            date.fromisoformat(meta["dt"])
        except ValueError:
            reasons.append(f"dt: {_show(meta['dt'])} is not a day of the calendar")
    if "source" in meta and meta["source"] not in limits["allowed_sources"]:
        reasons.append(f"source: {_show(meta['source'])} is not in allowed_sources; the pipeline would not start")
    if "key" in meta:
        if {"source", "dt", "batch_id"} <= meta.keys():
            # Built from the pattern of the EventBridge rule, so a key that passes is a key that starts it.
            expected = (limits["landing_key_pattern"].replace("{source}", meta["source"])
                        .replace("*", meta["dt"], 1).replace("*", meta["batch_id"], 1))
            if meta["key"] != expected:
                reasons.append(f"key: {_show(meta['key'])}, but source, dt and batch_id give {_show(expected)}")
        if any(name in meta["key"].lower() for name in _fault_classes()):
            reasons.append("key: contains the name of a fault class")
    return reasons


def _check_body(body: bytes, meta: dict) -> list[str]:
    """Only what data-interfaces-v1.md section 7 says about the file as a whole, not about its events."""
    if not body:
        return [f"{EVENTS}: empty"]
    found = {"object_sha256": object_sha256(body), "bytes": len(body),
             "row_count": body.count(b"\n") + (not body.endswith(b"\n"))}
    reasons = [f"{name}: {MANIFEST} says {meta[name]}, {EVENTS} has {value}"
               for name, value in found.items() if name in meta and meta[name] != value]
    if b"\r" in body:
        reasons.append(f"{EVENTS}: has CR bytes; a line ends with LF only")
    if not body.endswith(b"\n"):
        reasons.append(f"{EVENTS}: the last line does not end with LF")
    if body.startswith(b"\n") or b"\n\n" in body:
        reasons.append(f"{EVENTS}: has an empty line")
    if body.startswith(codecs.BOM_UTF8):
        reasons.append(f"{EVENTS}: starts with a byte order mark")
    return reasons


def check(folder: Path, limits: dict) -> Batch:
    """The batch, ready to send. Raises BatchError with every reason against it. Calls no service."""
    folder = Path(folder)
    try:
        present = {p.name: p.is_file() for p in folder.iterdir()}
    except OSError as err:
        raise BatchError([f"the folder cannot be read ({type(err).__name__})"]) from None
    reasons = [f"{name}: missing" for name in (EVENTS, MANIFEST) if not present.get(name)]
    reasons += [f"{_show(name)}: does not belong in the folder" for name in sorted(present) if name not in (EVENTS, MANIFEST)]

    meta: dict = {}
    if present.get(MANIFEST):
        meta, wrong = _read_manifest(folder / MANIFEST)
        reasons += wrong + _check_key(meta, limits)
    body = b""
    if present.get(EVENTS):
        limit = limits["max_object_bytes"]
        try:
            with (folder / EVENTS).open("rb") as file:
                body = file.read(limit + 1)  # enough to know that it is too large
        except OSError as err:
            reasons.append(f"{EVENTS}: cannot be read ({type(err).__name__})")
        else:
            if len(body) > limit:
                reasons.append(f"{EVENTS}: larger than max_object_bytes ({limit}); the pipeline would not start")
            else:
                reasons += _check_body(body, meta)
    if reasons:
        raise BatchError(reasons)
    return Batch(body=body, **{name: meta[name] for name in (*_TEXT, "row_count")})


# --- sending -------------------------------------------------------------------------------------

def _explain(err: Exception) -> str:
    """One masked line. A botocore ClientError is known by its ``response``: botocore may not be installed."""
    response = getattr(err, "response", None)
    response = response if isinstance(response, dict) else {}
    code = (response.get("Error") or {}).get("Code")
    status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    if status == 412 or code == "PreconditionFailed":
        return ("the key exists already and was not overwritten. If an earlier call broke off, the object there "
                "may be this batch: look up its batch_id in rl_ops.v_batch_status first")
    return f"{type(err).__name__}: {mask(str(err))}"


def make_client(profile: str):
    """The only place that imports boto3 and the only one that opens a session."""
    try:
        import boto3
        return boto3.Session(profile_name=profile, region_name=REGION).client("s3")
    except Exception as err:
        raise SendError(_explain(err)) from None


def send(client, bucket: str, batch: Batch) -> Sent:
    """One put. It never overwrites, never tries another key, and S3 verifies the bytes."""
    checksum = base64.b64encode(bytes.fromhex(batch.object_sha256)).decode("ascii")
    t_sent = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    try:
        response = client.put_object(Bucket=bucket, Key=batch.key, Body=batch.body, IfNoneMatch="*", ChecksumSHA256=checksum)
    except Exception as err:
        raise SendError(_explain(err)) from None  # the original text can hold the account ID
    return Sent(t_sent, response.get("VersionId"))


def main() -> int:
    ap = argparse.ArgumentParser(allow_abbrev=False, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path, help="folder with events.ndjson and batch.json")
    ap.add_argument("--bucket", required=True, help="name of the raw bucket")
    ap.add_argument("--operator-profile", default=None, help="AWS profile of the operator role; without it nothing is sent")
    args = ap.parse_args()
    if not _BUCKET.fullmatch(args.bucket):
        ap.error("--bucket is not a bucket name")
    if args.operator_profile is not None and not args.operator_profile.strip():
        ap.error("--operator-profile is empty")  # boto3 could fall back to another profile

    try:
        batch = check(args.folder, load_limits())
    except BatchError as err:
        for reason in err.reasons:
            print(f"refused: {reason}", file=sys.stderr)
        return 1
    # Neither the folder nor "drill" is printed: both can name the fault class.
    summary = [("bucket", mask(args.bucket)), ("key", batch.key), ("rows", batch.row_count), ("bytes", len(batch.body)),
               ("sha256", batch.object_sha256)]
    if args.operator_profile is None:
        title = "dry run, nothing was sent; --operator-profile <profile> would send:"
    else:
        try:
            sent = send(make_client(args.operator_profile), args.bucket, batch)
        except SendError as err:
            print(f"not sent: {err}", file=sys.stderr)
            return 1
        title = "sent:"
        summary += [("t_sent", sent.t_sent), ("version_id", sent.version_id or "none; the raw bucket must be versioned")]
    print(title)
    for name, value in summary:
        print(f"  {name:<11}{value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
