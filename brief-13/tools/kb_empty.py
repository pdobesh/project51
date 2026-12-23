"""Empty the two buckets of the knowledge index before `terraform destroy` (PLAN.md, phase 7 item 2).

    python tools/kb_empty.py --profile <profile>           count what is there
    python tools/kb_empty.py --profile <profile> --yes     delete all of it, for ever

Run by the owner, by hand, once, at the very end. Terraform refuses to delete a bucket that is not empty,
on purpose (force_destroy is false), and the index versions are not in its state. The tool deletes every
index of the vector bucket and every object version and delete marker of the documents bucket. It works on
these two buckets only: their names come from the account of the profile, never from the command line.

Order, so that a run may stop anywhere and be started again. Every run starts from a new listing:

1. Count and print. Without --yes this is all.
2. Refuse while the search is switched on, so that a live search is never emptied by mistake.
3. Delete the indexes. They go first, because everything that can rebuild them is in the other bucket.
4. Delete the object versions and delete markers.
5. List both buckets again. Only an empty listing counts as done, never the answer to a delete: S3 reports
   a key that it could not delete inside a successful answer.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # brief-13/, when it runs as a script

from kb import build_index, contract  # noqa: E402
from kb.build_index import Aws, BuildError  # noqa: E402

SWITCH = "/rl/data/kb/enabled"
BATCH = 1_000  # the most versions DeleteObjects takes
BUSY = build_index.BUSY | {"SlowDown", "InternalError", "ServiceUnavailable"}  # the last three are of S3
TRIES = 5  # deletes of what a new listing still shows


def connect(profile: str) -> Aws:
    import boto3  # not in the required check

    boto3.setup_default_session(profile_name=profile)
    return build_index.connect()


# --- what is there --------------------------------------------------------------------------------


def indexes(aws: Aws) -> list[str]:
    names, token = [], {}
    while True:
        page = aws.vectors.list_indexes(vectorBucketName=aws.vector_bucket, **token)
        names += [index["indexName"] for index in page["indexes"]]
        if not page.get("nextToken"):
            return names
        token = {"nextToken": page["nextToken"]}


def object_versions(aws: Aws) -> list[dict]:
    """Every version and every delete marker. Only a version has a size."""
    found, marker = [], {}
    while True:
        page = aws.s3.list_object_versions(Bucket=aws.docs_bucket, **marker)
        found += page.get("Versions", []) + page.get("DeleteMarkers", [])
        if not page.get("IsTruncated"):
            return found
        marker = {"KeyMarker": page["NextKeyMarker"], "VersionIdMarker": page["NextVersionIdMarker"]}


def count(aws: Aws) -> str:
    # GetIndex does not tell the number of vectors. Listing the keys takes one call for some hundred vectors.
    names, found = indexes(aws), object_versions(aws)
    versions = [entry for entry in found if "Size" in entry]
    objects = sum(entry["IsLatest"] for entry in versions)
    size = sum(entry["Size"] for entry in versions)
    lines = [f"Vector bucket: {len(names)} indexes"]
    lines += [f"  {name}: {sum(1 for _ in build_index.index_keys(aws, name)):,} vectors" for name in names]
    lines.append(
        f"Documents bucket: {objects:,} objects, {len(versions):,} versions, {len(found) - len(versions):,} delete"
        f" markers, {size:,} bytes"
    )
    return "\n".join(lines)


def switched_on(aws: Aws) -> bool:
    """As search/handler.py reads it: exactly `true` is on, anything else and a missing parameter is off.

    One difference: a parameter that cannot be read is off for the search, and it stops this tool. Each side
    does what cannot hurt.
    """
    try:
        return aws.ssm.get_parameter(Name=SWITCH)["Parameter"]["Value"] == "true"
    except Exception as error:
        if contract.error_code(error) == "ParameterNotFound":
            return False
        raise


# --- deleting -------------------------------------------------------------------------------------


def delete_indexes(aws: Aws, names: Sequence[str]) -> Counter[str]:
    for name in names:
        try:
            build_index.patiently(
                aws, lambda: aws.vectors.delete_index(vectorBucketName=aws.vector_bucket, indexName=name), BUSY
            )
        except Exception as error:
            if contract.error_code(error) != "NotFoundException":  # gone is what we want
                raise
    return Counter()


def delete_versions(aws: Aws, found: Sequence[dict]) -> Counter[str]:
    """Returns the codes of the keys S3 refused, with their number."""
    refused: Counter[str] = Counter()
    for start in range(0, len(found), BATCH):
        batch = [{"Key": entry["Key"], "VersionId": entry["VersionId"]} for entry in found[start : start + BATCH]]
        request = {"Bucket": aws.docs_bucket, "Delete": {"Objects": batch, "Quiet": True}}  # quiet: only errors
        answer = build_index.patiently(aws, lambda: aws.s3.delete_objects(**request), BUSY)
        refused.update(error["Code"] for error in answer.get("Errors", []))
    return refused


def until_empty(
    aws: Aws, what: str, listed: Callable[[Aws], list], delete: Callable[[Aws, list], Counter[str]]
) -> None:
    refused: Counter[str] = Counter()
    deletes = 0
    while left := listed(aws):
        if deletes == TRIES:
            codes = ", ".join(f"{code} {number:,} times" for code, number in sorted(refused.items()))
            raise BuildError(f"{len(left):,} {what} are still there after {TRIES} tries. Refused: {codes or 'nothing'}")
        if deletes:
            aws.sleep(2.0**deletes)
        refused = delete(aws, left)
        deletes += 1
    print(f"No {what} left.")


def empty(aws: Aws) -> None:
    until_empty(aws, "indexes", indexes, delete_indexes)
    until_empty(aws, "object versions and delete markers", object_versions, delete_versions)
    # The first bucket was empty some time ago. A run of kb-release could have written to it since.
    if indexes(aws) or object_versions(aws):
        raise BuildError("something was written while this ran: wait for the end of kb-release, then run this again")


def main(argv: Sequence[str] | None = None, aws: Aws | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--profile", required=True, help="AWS profile of the owner")
    parser.add_argument("--yes", action="store_true", help="delete everything; without this nothing is changed")
    args = parser.parse_args(argv)

    def action() -> int:
        client = aws or connect(args.profile)
        print(count(client))
        print(
            "Deleting this cannot be undone. The manifests and the release records (kb/manifests/ in the bucket) go"
            " too: what is not committed in kb/release/ is lost."
        )
        on = switched_on(client)
        if not args.yes:
            print(f"The search is switched {'on: switch it off first' if on else 'off'}.")
            print("Nothing was changed. Add --yes to delete all of it.")
            return 0
        if on:
            raise BuildError(
                f"the search is switched on, so nothing was deleted. Set {SWITCH} to false, then run this again:\n"
                f"  aws ssm put-parameter --name {SWITCH} --value false --overwrite --region {build_index.REGION}"
                " --profile <profile>"
            )
        empty(client)
        print("Both buckets are empty. Next: terraform destroy of infra/13-kb.")
        return 0

    return build_index.guarded("kb_empty", action)


if __name__ == "__main__":
    sys.exit(main())
