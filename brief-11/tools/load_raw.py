#!/usr/bin/env python3
"""Uploads build/raw/ to incoming/ of the raw bucket and never overwrites a key. Owner only.

    python tools/load_raw.py --check                    # look at the files only, no AWS
    python tools/load_raw.py --profile <profile>        # compare with the bucket, ask, upload

The generated volume is in another folder: add --folder build/volume.

All files are checked before the first call to AWS, and one bad file stops the run: the path must be
source=<source>/dt=<date>/batch=<batch_id>/events.ndjson, the source must be in collectors/sources.yaml, and every
event must belong to that path, be canonical JSON and carry the right hash. The batch must fit the commit and the
revision in sources.yaml, so an old build is not uploaded. Then the tool reads the projection of rl_raw.events:
Athena shows a source or day outside it as no rows, without an error, so such a file is refused too.

Each file is new, existing (same bytes) or different (same key, other bytes). With a different file nothing is
uploaded: a corrected collector needs a higher `revision` in sources.yaml, which gives new keys.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from collectors.common import (  # noqa: E402
    SOURCES_FILE, batch_id, canonical_json, content_sha256, load_sources, object_path,
)
from tools.empty_buckets import Refused, refuse_read_only  # noqa: E402
from tools.probe_safety import Masker, error_facts  # noqa: E402
from tools.teardown import REGION, connect  # noqa: E402

RELATIVE = re.compile(r"source=([a-z][a-z0-9_]{0,63})/dt=(\d{4}-\d{2}-\d{2})/batch=([0-9a-f]{16})/events\.ndjson")
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")
SHOWN = 20  # problems and keys printed per kind


class RawFile(NamedTuple):
    path: Path
    relative: str
    source: str
    day: str
    events: int
    synthetic: int
    size: int
    sha256: str  # base64, as S3 writes it


def check_file(path: Path, relative: str, sources: dict[str, dict]) -> RawFile:
    match = RELATIVE.fullmatch(relative)
    if not match:
        raise Refused("the path is not source=<source>/dt=<date>/batch=<batch_id>/events.ndjson")
    source, day, _ = match.groups()
    if source not in sources:
        raise Refused(f"the source {source} is not in sources.yaml")
    try:
        date.fromisoformat(day)
    except ValueError:
        raise Refused(f"{day} is not a date") from None
    digest, size, number, synthetic = hashlib.sha256(), 0, 0, 0
    with path.open("rb") as file:
        for number, line in enumerate(file, start=1):
            digest.update(line)
            size += len(line)
            try:
                synthetic += check_line(line, relative, sources[source])["synthetic"]
            except Refused as exc:
                raise Refused(f"line {number}: {exc}") from None
    if not number:
        raise Refused("the file is empty")
    return RawFile(path, relative, source, day, number, synthetic, size,
                   base64.b64encode(digest.digest()).decode("ascii"))


def check_line(line: bytes, relative: str, source: dict) -> dict:
    try:
        event = json.loads(line)
        canonical = canonical_json(event).encode("ascii") + b"\n"
    except ValueError:  # also bytes that are not UTF-8, and NaN
        raise Refused("not JSON") from None
    if line != canonical:
        raise Refused("not canonical JSON that ends with LF")
    try:
        if not TIME.fullmatch(event["occurred_at"]) or not isinstance(event["synthetic"], bool):
            raise Refused("occurred_at or synthetic has the wrong form")
        if object_path(event) != relative:
            raise Refused("the source, day or batch of the event does not match the path")
        if event["content_sha256"] != content_sha256(event):
            raise Refused("content_sha256 is not the hash of the event")
        commit = event["source_commit"]
    except (KeyError, TypeError):
        raise Refused("a field of the envelope is missing or has the wrong type") from None
    if source["collector"] and commit != source["commit"]:
        raise Refused("source_commit is not the pin in sources.yaml; collect again")
    # Brief 12 draws its batch IDs from a seed; its sources have no commit.
    if source["commit"]:
        wanted = batch_id(event["source"], event["occurred_at"][:10], commit, source["revision"])
        if event["batch_id"] != wanted:
            raise Refused("batch_id does not fit the commit and the revision in sources.yaml; collect again")
    return event


def collect(folder: Path, sources: dict[str, dict]) -> tuple[list[RawFile], list[str]]:
    """(good files, problems). Every file below the folder must be a batch."""
    files, problems = [], []
    for path in sorted(folder.rglob("*")):
        if path.is_dir():
            continue
        relative = path.relative_to(folder).as_posix()
        try:
            files.append(check_file(path, relative, sources))
        except Refused as exc:
            problems.append(f"{relative}: {exc}")
    return files, problems


def not_projected(glue, files: list[RawFile], today: date) -> list[str]:
    """Files that rl_raw.events would hide."""
    table = glue.get_table(DatabaseName="rl_raw", Name="events")["Table"]["Parameters"]
    sources = table["projection.source.values"].split(",")
    first, last = table["projection.dt.range"].split(",")
    if last != "NOW+1DAYS":
        raise Refused(f"rl_raw.events ends its days at {last}; this tool knows only NOW+1DAYS")
    end = (today + timedelta(days=1)).isoformat()
    problems = []
    for file in files:
        if file.source not in sources:
            problems.append(f"{file.relative}: rl_raw.events does not know the source yet; apply 11-lake first")
        elif not first <= file.day <= end:
            problems.append(f"{file.relative}: rl_raw.events shows only {first} to {end}")
    return problems


def code(exc: Exception) -> str:
    return str(((getattr(exc, "response", None) or {}).get("Error") or {}).get("Code"))


def compare(s3, bucket: dict, file: RawFile) -> str:
    """new, existing or different."""
    key = f"incoming/{file.relative}"
    try:
        head = s3.head_object(**bucket, Key=key, ChecksumMode="ENABLED")
    except Exception as exc:
        if code(exc) in ("404", "NoSuchKey", "NotFound"):
            return "new"
        raise
    if head["ContentLength"] != file.size:
        return "different"
    found = head.get("ChecksumSHA256")
    if not found:  # written by another tool
        digest = hashlib.sha256()
        for chunk in s3.get_object(**bucket, Key=key)["Body"].iter_chunks():
            digest.update(chunk)
        found = base64.b64encode(digest.digest()).decode("ascii")
    return "existing" if found == file.sha256 else "different"


def upload(s3, bucket: dict, file: RawFile) -> str:
    """uploaded, existing or different. S3 refuses the write when the key has appeared since the comparison."""
    body = file.path.read_bytes()
    if base64.b64encode(hashlib.sha256(body).digest()).decode("ascii") != file.sha256:
        raise Refused(f"{file.relative} changed after the check")
    try:
        s3.put_object(**bucket, Key=f"incoming/{file.relative}", Body=body, IfNoneMatch="*",
                      ContentType="application/x-ndjson", ChecksumSHA256=file.sha256)
    except Exception as exc:
        if code(exc) != "PreconditionFailed":
            raise
        return compare(s3, bucket, file)
    return "uploaded"


def show(say, title: str, lines: list[str]) -> None:
    say(f"{title}: {len(lines)}")
    for line in lines[:SHOWN]:
        say(f"  {line}")
    if len(lines) > SHOWN:
        say(f"  and {len(lines) - SHOWN} more")


def show_sources(say, files: list[RawFile]) -> None:
    for source in sorted({file.source for file in files}):
        mine = [file for file in files if file.source == source]
        say(f"  {source}: {len(mine)} files, {sum(file.events for file in mine)} events, "
            f"{sum(file.synthetic for file in mine)} of them synthetic")


def load(client_for, files: list[RawFile], account: str, today: date, ask, say) -> int:
    problems = not_projected(client_for("glue", REGION), files, today)
    if problems:
        show(say, "Refused, nothing was uploaded", problems)
        return 1
    s3 = client_for("s3", REGION)
    bucket = {"Bucket": f"rl-data-raw-{account}-{REGION}", "ExpectedBucketOwner": account}
    groups: dict[str, list[RawFile]] = {"new": [], "existing": [], "different": []}
    for file in files:
        groups[compare(s3, bucket, file)].append(file)
    say(f"existing: {len(groups['existing'])}")
    show(say, "new", [file.relative for file in groups["new"]])
    show(say, "different", [file.relative for file in groups["different"]])
    if groups["different"]:
        say("Nothing was uploaded. Raise `revision` of the source in sources.yaml and collect again.")
        return 1
    if not groups["new"]:
        say("Nothing to upload.")
        return 0
    size = sum(file.size for file in groups["new"])
    if ask(f"Upload {len(groups['new'])} files, {size} bytes, to incoming/ of rl-data-raw? Type yes: ").strip() != "yes":
        say("Nothing was uploaded.")
        return 1
    results = {"uploaded": 0, "existing": 0, "different": 0}
    try:
        for file in groups["new"]:
            results[upload(s3, bucket, file)] += 1
    finally:  # also after an error: what is there stays, and a second run goes on from it
        say(f"Uploaded {results['uploaded']} of {len(groups['new'])} files. Written by someone else meanwhile: "
            f"{results['existing']} with the same bytes, {results['different']} with other bytes.")
    return 1 if results["different"] else 0


def main(argv=None, client_for=None, ask=input, say=print, today: date | None = None) -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="look at the files only, no AWS")
    mode.add_argument("--profile", help="the owner's AWS profile")
    parser.add_argument("--folder", type=Path, default=ROOT / "build" / "raw")
    parser.add_argument("--sources", type=Path, default=SOURCES_FILE)
    args = parser.parse_args(argv)

    files, problems = collect(args.folder, load_sources(args.sources))
    if problems:
        show(say, "Refused, nothing was uploaded", problems)
        return 1
    if not files:
        say("There is no file to upload. Run the collectors first.")
        return 1
    say(f"{len(files)} files with {sum(file.events for file in files)} events are good.")
    show_sources(say, files)
    if args.check:
        return 0

    masker = Masker(None)
    try:
        client_for = client_for or connect(args.profile)
        identity = client_for("sts", REGION).get_caller_identity()
        masker = Masker(identity["Account"])
        refuse_read_only(identity)
        return load(client_for, files, identity["Account"], today or datetime.now(timezone.utc).date(), ask, say)
    except Refused as exc:
        say(f"Refused: {masker.text(str(exc))}")
    except Exception as exc:
        facts = error_facts(exc, masker)
        say(f"Failed: {facts['code']}: {facts['message']}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
