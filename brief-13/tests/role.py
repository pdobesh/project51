"""Whether the role rl-data-ci-index allows what the pipeline does.

The policy and the code are written apart. A gap between them would show only in the first run in AWS.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable

from bootstrap import render


def _needs(name: str, request: dict) -> list[tuple[str, str]]:
    """The actions of one call and the resource of each, as in the service authorization reference."""
    region, account = render.TEST_VALUES["region"], render.TEST_VALUES["account_id"]
    documents = f"arn:aws:s3:::{render.TEST_VALUES['kb_docs_bucket']}"
    vectors = f"arn:aws:s3vectors:{region}:{account}:bucket/{render.TEST_VALUES['kb_vector_bucket']}"
    action = "".join(part.capitalize() for part in name.split("_"))
    if name == "invoke_model":
        return [("bedrock:InvokeModel", f"arn:aws:bedrock:{region}::foundation-model/{request['modelId']}")]
    if name == "invoke":
        return [("lambda:InvokeFunction", f"arn:aws:lambda:{region}:{account}:function:{request['FunctionName']}")]
    if name in ("get_parameter", "put_parameter"):
        return [(f"ssm:{action}", f"arn:aws:ssm:{region}:{account}:parameter{request['Name']}")]
    if name == "list_objects_v2":
        return [("s3:ListBucket", documents)]
    if name in ("get_object", "put_object"):
        return [(f"s3:{action}", f"{documents}/{request['Key']}")]
    if name == "list_indexes":
        return [("s3vectors:ListIndexes", vectors)]
    actions = [action]
    if "tags" in request:
        actions.append("TagResource")
    if name == "query_vectors" and ("filter" in request or request.get("returnMetadata")):
        actions.append("GetVectors")
    return [(f"s3vectors:{one}", f"{vectors}/index/{request['indexName']}") for one in actions]


def _listed(value: str | list[str]) -> list[str]:
    return [value] if isinstance(value, str) else value


def check(calls: Iterable[tuple[str, dict]], *expected: str) -> None:
    """Every call is allowed. `expected` are actions that must be among them, so that the check is not empty."""
    wanted = {need for name, request in calls for need in _needs(name, request)}
    assert {action for action, _ in wanted} >= set(expected)
    allowed = [
        (action, resource)
        for statement in render.render("rl-data-ci-index")["Statement"]
        for action in _listed(statement["Action"])
        for resource in _listed(statement["Resource"])
    ]
    refused = [
        need
        for need in sorted(wanted)
        if not any(need[0] == action and fnmatch.fnmatchcase(need[1], pattern) for action, pattern in allowed)
    ]
    assert refused == []
