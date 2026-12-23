#!/usr/bin/env python3
"""Deletes all objects of one bucket of 11-lake, with their versions, delete markers and open uploads. Owner only.

    python tools/empty_buckets.py --profile <profile> --bucket rl-data-athena-results
    python tools/empty_buckets.py --profile <profile> --bucket rl-data-lake --prefix serve/

This cannot be undone. It is the step before the destroy of 11-lake (tools/teardown.py has the whole order). The
bucket itself stays. One bucket per run, only one of the three below, only with the tags of 11-lake, and only after
you have typed a sentence with its name. A bucket is refused while a Glue table that dbt or a migration made still
points into it: drop those tables first. With --prefix all this holds for one folder of the bucket, and the rest
stays.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.probe_safety import Masker, error_facts  # noqa: E402
from tools.teardown import LAKE_BUCKETS, LOOKUPS, REGION, connect, names, tables  # noqa: E402

TAGS = {"Repo": "project51", "ManagedBy": "11-lake"}
# Terraform owns these two. They hold no data of their own and go with the destroy.
EXTERNAL_TABLES = {("rl_raw", "events"), ("rl_raw", "quarantine_events")}


class Refused(Exception):
    """Nothing was deleted, or the deletion stopped. The message says why."""


def refuse_read_only(identity: dict) -> None:
    if "claude-ro" in identity["Arn"]:
        raise Refused("this is the read-only identity of Claude. Only the owner runs this tool")


def folder(text: str) -> str:
    """The type of --prefix. The slash at the end keeps serve/ from matching server/ too."""
    if not re.fullmatch(r"([A-Za-z0-9_=-]+/)+", text):
        raise argparse.ArgumentTypeError("a prefix is one or more folder names, each with a slash behind it")
    return text


def pages(s3, bucket: dict, prefix: str):
    """The versions and delete markers below the prefix, page by page."""
    parameters = bucket | {"Prefix": prefix}
    while True:
        answer = s3.list_object_versions(**parameters)
        yield [{"Key": item["Key"], "VersionId": item["VersionId"]}
               for item in answer.get("Versions", []) + answer.get("DeleteMarkers", [])]
        if not answer.get("IsTruncated"):
            return
        parameters["KeyMarker"] = answer["NextKeyMarker"]
        parameters["VersionIdMarker"] = answer["NextVersionIdMarker"]


def uploads(s3, bucket: dict, prefix: str) -> list[dict]:
    """The first page of open multipart uploads."""
    return s3.list_multipart_uploads(**bucket, Prefix=prefix).get("Uploads", [])


def tables_in(glue, place: str) -> list[str]:
    """Tables whose files are in this place, or whose folder has this place in it."""
    databases = names(glue, next(lookup for lookup in LOOKUPS if lookup.kind == "database"))
    return [f"{database}.{table}" for database in databases for table, location in tables(glue, database).items()
            if (location.startswith(place) or location and place.startswith(location.rstrip("/") + "/"))
            and (database, table) not in EXTERNAL_TABLES]


def check(client_for, bucket: dict, prefix: str) -> None:
    found = client_for("s3", REGION).get_bucket_tagging(**bucket)["TagSet"]
    tags = {tag["Key"]: tag["Value"] for tag in found}
    if any(tags.get(key) != value for key, value in TAGS.items()):
        raise Refused("the bucket does not carry the tags of 11-lake")
    in_use = tables_in(client_for("glue", REGION), f"s3://{bucket['Bucket']}/{prefix}")
    if in_use:
        raise Refused(f"drop these tables first: {', '.join(sorted(in_use))}")


def empty(s3, bucket: dict, prefix: str) -> int:
    """Deletes until a look at the place finds nothing. Returns the number of deleted versions and markers."""
    deleted = 0
    while True:
        first = next(pages(s3, bucket, prefix))
        open_uploads = uploads(s3, bucket, prefix)
        if not first and not open_uploads:
            return deleted
        for upload in open_uploads:
            s3.abort_multipart_upload(**bucket, Key=upload["Key"], UploadId=upload["UploadId"])
        if first:
            errors = s3.delete_objects(**bucket, Delete={"Objects": first, "Quiet": True}).get("Errors", [])
            if errors:
                codes = ", ".join(sorted({str(error.get("Code")) for error in errors}))
                raise Refused(f"stopped after {deleted + len(first) - len(errors)} deletions: "
                              f"{len(errors)} objects were not deleted ({codes})")
            deleted += len(first)


def main(argv=None, client_for=None, ask=input, say=print) -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", required=True, help="the owner's AWS profile")
    parser.add_argument("--bucket", required=True, choices=LAKE_BUCKETS,
                        help="the name without the account and the Region")
    parser.add_argument("--prefix", type=folder, help="only this folder, for example serve/")
    args = parser.parse_args(argv)
    # An empty --prefix was refused above, so an unset shell variable never means the whole bucket.
    prefix = args.prefix or ""
    place = f"{args.bucket} {prefix}".strip()
    masker = Masker(None)
    try:
        client_for = client_for or connect(args.profile)
        identity = client_for("sts", REGION).get_caller_identity()
        account = identity["Account"]
        masker = Masker(account)
        refuse_read_only(identity)
        bucket = {"Bucket": f"{args.bucket}-{account}-{REGION}", "ExpectedBucketOwner": account}
        check(client_for, bucket, prefix)
        s3 = client_for("s3", REGION)
        count = sum(len(page) for page in pages(s3, bucket, prefix))
        open_uploads = len(uploads(s3, bucket, prefix))
        if not count and not open_uploads:
            say(f"{place} is empty.")
            return 0
        say(f"{place}: {count} object versions and delete markers, {open_uploads} open uploads on the first page.")
        say("All of them will be deleted for good.")
        sentence = f"empty {place}"
        if ask(f"Type '{sentence}' to go on: ").strip() != sentence:
            say("Nothing was deleted.")
            return 1
        say(f"Deleted {empty(s3, bucket, prefix)} versions and markers. {place} is empty.")
        return 0
    except Refused as exc:
        say(f"Refused: {masker.text(str(exc))}")
        return 1
    except Exception as exc:
        facts = error_facts(exc, masker)
        say(f"Failed: {facts['code']}: {facts['message']}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
