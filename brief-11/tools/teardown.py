#!/usr/bin/env python3
"""What is left of project51 in the account. Reads only; it has no code that deletes.

    python tools/teardown.py --check --profile <read-only profile>

Exit code: 0 nothing is left, 1 something is left, 2 a part could not be checked.

The order of the clean-up (PLAN.md, 10.2, point 2), all steps by the owner:
  1. Close the pull requests: the workflow drops the databases rl_pr_<number>.
  2. Destroy 15-action and 15-triage. First wait until no execution of rl-data-action runs.
  3. DROP TABLE for every table of rl_serve, through Athena, then tools/empty_buckets.py for rl-data-lake with
     --prefix serve/. The database belongs to 14-serve, so this comes before its destroy.
  4. Destroy 14-serve, 13-kb and 12-ingest, in this order.
  5. DROP TABLE for every other Iceberg table, through Athena, so that the files go too.
  6. tools/empty_buckets.py for rl-data-raw, rl-data-lake and rl-data-athena-results.
  7. Destroy 11-lake, then the bootstrap.
  8. This check.

It does not look at the state files in the shared state bucket, which stay, nor at GitHub. CloudWatch keeps old
metrics; they cannot be deleted and cost nothing.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import NamedTuple

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.probe_safety import Masker, error_facts  # noqa: E402

REGION = "eu-north-1"
LAKE_BUCKETS = ("rl-data-raw", "rl-data-lake", "rl-data-athena-results")


class Lookup(NamedTuple):
    kind: str
    service: str
    operation: str                  # method of the boto3 client
    parameters: dict
    items: str                      # field of the answer with the list
    name: str | None                # field of an item, or None when the item is the name
    prefixes: tuple[str, ...]
    token: tuple[str, str] | None   # field of the answer, parameter of the next call


LOOKUPS = (
    Lookup("bucket", "s3", "list_buckets", {"MaxBuckets": 1000}, "Buckets", "Name", ("rl-data-",),
           ("ContinuationToken", "ContinuationToken")),
    Lookup("vector bucket", "s3vectors", "list_vector_buckets", {}, "vectorBuckets", "vectorBucketName",
           ("rl-data-",), ("nextToken", "nextToken")),
    Lookup("database", "glue", "get_databases", {}, "DatabaseList", "Name", ("rl_",), ("NextToken", "NextToken")),
    Lookup("workgroup", "athena", "list_work_groups", {}, "WorkGroups", "Name", ("rl-data-",),
           ("NextToken", "NextToken")),
    Lookup("state machine", "stepfunctions", "list_state_machines", {}, "stateMachines", "name", ("rl-data-",),
           ("nextToken", "nextToken")),
    Lookup("schedule", "scheduler", "list_schedules", {}, "Schedules", "Name", ("rl-data-",),
           ("NextToken", "NextToken")),
    Lookup("schedule group", "scheduler", "list_schedule_groups", {}, "ScheduleGroups", "Name", ("rl-data-",),
           ("NextToken", "NextToken")),
    Lookup("event rule", "events", "list_rules", {}, "Rules", "Name", ("rl-data-",), ("NextToken", "NextToken")),
    Lookup("function", "lambda", "list_functions", {}, "Functions", "FunctionName", ("rl-data-",),
           ("NextMarker", "Marker")),
    Lookup("DynamoDB table", "dynamodb", "list_tables", {}, "TableNames", None, ("rl-data-",),
           ("LastEvaluatedTableName", "ExclusiveStartTableName")),
    Lookup("parameter", "ssm", "get_parameters_by_path", {"Path": "/rl/data/", "Recursive": True}, "Parameters",
           "Name", ("/rl/data/",), ("NextToken", "NextToken")),
    Lookup("log group", "logs", "describe_log_groups", {}, "logGroups", "logGroupName",
           ("/aws/lambda/rl-data-", "/aws/vendedlogs/states/rl-data-",
            "/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/rl-data-"), ("nextToken", "nextToken")),
    Lookup("gateway", "bedrock-agentcore-control", "list_gateways", {}, "items", "name", ("rl-data-",),
           ("nextToken", "nextToken")),
    Lookup("policy engine", "bedrock-agentcore-control", "list_policy_engines", {}, "policyEngines", "name",
           ("rl_data_",), ("nextToken", "nextToken")),
    Lookup("role", "iam", "list_roles", {"PathPrefix": "/rl/data/"}, "Roles", "RoleName", ("",),
           ("Marker", "Marker")),
    Lookup("policy", "iam", "list_policies", {"Scope": "Local", "PathPrefix": "/rl/data/"}, "Policies",
           "PolicyName", ("",), ("Marker", "Marker")),
)


def connect(profile: str):
    """(client_for, identity) of a named profile."""
    import boto3

    session = boto3.Session(profile_name=profile, region_name=REGION)

    def client_for(service: str, region: str):
        return session.client(service, region_name=region)

    return client_for


def everything(client, lookup: Lookup) -> list:
    """All items of all pages."""
    items, parameters = [], dict(lookup.parameters)
    while True:
        answer = getattr(client, lookup.operation)(**parameters)
        items += answer.get(lookup.items, [])
        token = answer.get(lookup.token[0])
        if not token:
            return items
        if parameters.get(lookup.token[1]) == token:
            raise RuntimeError("the same page came twice")
        parameters[lookup.token[1]] = token


def names(client, lookup: Lookup) -> list[str]:
    found = [item if lookup.name is None else item[lookup.name] for item in everything(client, lookup)]
    return sorted(name for name in found if name.startswith(lookup.prefixes))


def tables(glue, database: str) -> dict[str, str]:
    """Name and location of every table of one Glue database."""
    lookup = Lookup("table", "glue", "get_tables", {"DatabaseName": database}, "TableList", "Name", ("",),
                    ("NextToken", "NextToken"))
    return {table["Name"]: (table.get("StorageDescriptor") or {}).get("Location") or ""
            for table in everything(glue, lookup)}


def find_left(client_for, masker: Masker) -> tuple[list[str], list[str]]:
    """(what is left, what could not be checked). A failed lookup never counts as nothing left."""
    left, unknown = [], []

    def attempt(label: str, action):
        try:
            return action()
        except Exception as exc:
            facts = error_facts(exc, masker)
            unknown.append(f"{label}: {facts['code']}: {facts['message']}")
            return None

    for lookup in LOOKUPS:
        found = attempt(lookup.kind, lambda: names(client_for(lookup.service, REGION), lookup))
        for name in found or []:
            left.append(f"{lookup.kind} {masker.text(name)}")
            if lookup.kind == "database":
                in_it = attempt(f"tables of {name}", lambda: tables(client_for("glue", REGION), name))
                left += [f"table {name}.{table}" for table in sorted(in_it or {})]
    return left, unknown


def main(argv=None, client_for=None, say=print) -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", required=True, help="list what is left; there is no other mode")
    parser.add_argument("--profile", required=True, help="a read-only AWS profile is enough")
    args = parser.parse_args(argv)
    masker = Masker(None)
    try:
        client_for = client_for or connect(args.profile)
        masker = Masker(client_for("sts", REGION).get_caller_identity()["Account"])
    except Exception as exc:
        facts = error_facts(exc, masker)
        say(f"No access to AWS: {facts['code']}: {facts['message']}")
        return 2
    left, unknown = find_left(client_for, masker)
    for line in left:
        say(f"left: {line}")
    for line in unknown:
        say(f"NOT CHECKED: {line}")
    say(f"{len(left)} things are left, {len(unknown)} lookups failed.")
    return 2 if unknown else 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
