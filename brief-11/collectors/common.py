"""What all collectors share: canonical JSON, hashes, times, reading from Git, validation, output.

The rules are in data-interfaces-v1.md, sections 1, 2, 3 and 7. Nothing here calls AWS or reads a
working tree of a source repository.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "contracts"
SOURCES_FILE = ROOT / "collectors" / "sources.yaml"
SCHEMA_VERSION = 1
# Same list as HASH_EXCLUDED_FIELDS in brief-12/ops/events.py; a test compares both functions.
HASH_EXCLUDED_FIELDS = frozenset({"content_sha256", "batch_id", "source_commit", "source_path"})
SOURCE_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{3})?Z")


class CollectError(Exception):
    """A record does not fit the contract. The collector stops; it never guesses and never skips."""


# Canonical JSON and hashes ------------------------------------------------------------------------

def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def event_id(event_type: str, source_repo: str, key: Iterable[Any]) -> str:
    return sha256_json([event_type, source_repo, *key])


def batch_id(source: str, dt: str, source_commit: str, revision: int) -> str:
    return sha256_json([source, dt, source_commit, revision])[:16]


def content_sha256(event: dict) -> str:
    return sha256_json({k: v for k, v in event.items() if k not in HASH_EXCLUDED_FIELDS})


# Values -------------------------------------------------------------------------------------------

def _parse(text: str) -> datetime:
    if not isinstance(text, str) or not SOURCE_TIME.fullmatch(text):
        raise CollectError("a time is missing or not in the form YYYY-MM-DDTHH:MM:SS[.mmm]Z")
    return datetime.fromisoformat(text)


def format_time(moment: datetime) -> str:
    moment = moment.astimezone(timezone.utc)
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{moment.microsecond // 1000:03d}Z"


def utc_ms(text: str | None) -> str | None:
    return None if text is None else format_time(_parse(text))


def seconds(value: float | None) -> float | None:
    return None if value is None else round(float(value), 1)


def seconds_between(start: str | None, end: str | None) -> float | None:
    if start is None or end is None:
        return None
    return seconds((_parse(end) - _parse(start)).total_seconds())


def money(value: Decimal | str) -> str:
    """Decimal USD without exponent and trailing zeros, as project50: evals/suite.py writes it."""
    return format(Decimal(value).normalize(), "f")


# Reading from Git ---------------------------------------------------------------------------------

class GitRepo:
    """Files of one local clone at one commit. Reads objects only: no fetch, no checkout, no write."""

    def __init__(self, clone: Path, commit: str):
        self.clone, self.commit = Path(clone), commit
        if not re.fullmatch(r"[0-9a-f]{40}", commit or ""):
            raise CollectError("the pin in sources.yaml is not a full commit hash")
        if not self.clone.is_dir():
            raise CollectError(f"no clone {self.clone.name} below the folder given with --clones")

    def _git(self, *args: str, stdin: bytes | None = None) -> bytes:
        # A missing object must be an error, never a download.
        env = {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1"}
        done = subprocess.run(["git", "-C", str(self.clone), *args], input=stdin, capture_output=True, env=env)
        if done.returncode:
            reason = done.stderr.decode("utf-8", "replace").strip().splitlines()
            raise CollectError(f"git {args[0]} failed in {self.clone.name}: {reason[0] if reason else 'no message'}")
        return done.stdout

    def paths(self, prefix: str) -> list[str]:
        out = self._git("ls-tree", "-r", "-z", "--name-only", "--full-tree", self.commit, "--", prefix)
        return sorted(p for p in out.decode("utf-8").split("\0") if p)

    def read_json(self, paths: Iterable[str]) -> dict[str, Any]:
        """All files with one git process; a process per file takes minutes on Windows."""
        paths = list(paths)
        if not paths:
            return {}
        out = self._git("cat-file", "--batch", stdin="".join(f"{self.commit}:{p}\n" for p in paths).encode("utf-8"))
        files, at = {}, 0
        for path in paths:
            end = out.index(b"\n", at)
            header = out[at:end].split()
            if len(header) != 3 or header[1] != b"blob":
                raise CollectError(f"{path} is not a file at the pinned commit")
            start, size = end + 1, int(header[2])
            files[path] = parse_json(out[start:start + size], path)
            at = start + size + 1
        return files


def parse_json(data: bytes, path: str) -> Any:
    def refuse(name: str) -> None:
        raise CollectError(f"{path} holds {name}")

    try:
        return json.loads(data.decode("utf-8"), parse_constant=refuse)
    except ValueError as exc:
        raise CollectError(f"{path} is not valid JSON") from exc


# Events -------------------------------------------------------------------------------------------

def make_event(source: dict, event_type: str, key: Iterable[Any], occurred_at: str | None, source_path: str,
               payload: dict, synthetic: bool = False) -> dict:
    """An event without batch_id and content_sha256, which seal() adds. `source` is an entry of
    sources.yaml with its name under "name"."""
    key = list(key)
    if any(part is None or part == "" for part in key):
        raise CollectError(f"{source_path}: a part of the natural key is missing")
    if occurred_at is None:
        raise CollectError(f"{source_path}: occurred_at is missing")
    return {
        "event_id": event_id(event_type, source["repository"], key),
        "event_type": event_type,
        "schema_version": SCHEMA_VERSION,
        "source": source["name"],
        "occurred_at": utc_ms(occurred_at),
        "source_repo": source["repository"],
        "source_commit": source["commit"],
        "source_path": source_path,
        "synthetic": synthetic,
        "payload": payload,
    }


def seal(event: dict, revision: int) -> dict:
    out = dict(event)
    out["batch_id"] = batch_id(event["source"], event["occurred_at"][:10], event["source_commit"], revision)
    out["content_sha256"] = content_sha256(event)
    return out


@lru_cache(maxsize=None)
def _validator(name: str):
    from jsonschema import Draft202012Validator

    path = CONTRACTS / f"{name}.schema.json"
    if not path.is_file():
        raise CollectError(f"no contract {name}")
    schema = json.loads(path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def problems(event: dict) -> list[str]:
    """Where an event breaks the envelope or the schema of its type. Names fields, never their values."""
    def where(prefix: str, name: str, value: Any) -> list[str]:
        return [f"{prefix}{'/'.join(map(str, e.absolute_path)) or '.'}: breaks {e.validator}"
                for e in _validator(name).iter_errors(value)]

    found = where("", "envelope-v1", event)
    if not found:
        found = where("payload/", f"{event['event_type']}-v{event['schema_version']}", event["payload"])
    if not found and event["content_sha256"] != content_sha256(event):
        found = ["content_sha256: is not the hash of the event"]
    return sorted(found)


# Output -------------------------------------------------------------------------------------------

def sort_key(event: dict) -> tuple[str, str, str]:
    return event["occurred_at"], event["event_type"], event["event_id"]


def object_path(event: dict) -> str:
    return f"source={event['source']}/dt={event['occurred_at'][:10]}/batch={event['batch_id']}/events.ndjson"


def batches(events: Iterable[dict], revision: int) -> dict[str, bytes]:
    """Object path below the raw folder -> content. Every event is checked."""
    seen: set[str] = set()
    objects: dict[str, list[dict]] = defaultdict(list)
    for event in events:
        event = seal(event, revision)
        found = problems(event)
        if found:
            raise CollectError(f"{event['source_path']}: {event['event_type']} breaks its contract: {'; '.join(found)}")
        if event["event_id"] in seen:
            raise CollectError(f"{event['source_path']}: event_id occurs twice")
        seen.add(event["event_id"])
        objects[object_path(event)].append(event)
    return {path: "".join(canonical_json(e) + "\n" for e in sorted(rows, key=sort_key)).encode("ascii")
            for path, rows in sorted(objects.items())}


def digest(hashes: dict[str, str]) -> str:
    """One hash over a set of objects: SHA-256 of the lines `<sha256>  <path>`, sorted by path."""
    return hashlib.sha256("".join(f"{h}  {path}\n" for path, h in sorted(hashes.items())).encode("ascii")).hexdigest()


def write_source(out: Path, source: str, objects: dict[str, bytes]) -> None:
    """Replaces the folder of this source, so that no batch of an older pin stays behind."""
    folder = Path(out) / f"source={source}"
    if folder.exists():
        shutil.rmtree(folder)
    for path, data in objects.items():
        target = Path(out) / path
        target.parent.mkdir(parents=True)
        target.write_bytes(data)


def load_sources(path: Path = SOURCES_FILE) -> dict[str, dict]:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))["sources"]
    return {name: {**entry, "name": name} for name, entry in sorted(raw.items())}
