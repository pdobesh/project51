"""Ask cedarpy for the decision on one call, with the request the gateway builds (the form Brief 14 uses):
principal AgentCore::IamEntity whose id is the assumed-role ARN, action "evidence___<tool>", the gateway as
resource, the tool arguments as context.input.

Offline and Cedar only. The Cedar release inside AgentCore can differ from cedarpy's, so the live matrix is the
proof; this one catches a mistake before an apply.
"""

from __future__ import annotations

from pathlib import Path

import cedarpy
import yaml

from gateway.policies import render

MATRIX = Path(__file__).with_name("decision_matrix.yaml")
SESSION = "matrix-role-session"

# Tool -> arguments and their JSON types, docs/interfaces.md section 4.
ARGUMENTS = {
    "get_batch_summary": {"batch_id": "string"},
    "get_check_results": {"batch_id": "string"},
    "get_schema_diff": {"batch_id": "string"},
    "get_column_stats": {"batch_id": "string", "column": "string"},
    "get_recent_batches": {"source": "string", "days": "integer"},
}


def load() -> list[dict]:
    return yaml.safe_load(MATRIX.read_text(encoding="utf-8"))["rows"]


def policies() -> str:
    """The rendered policies as one set, the way the engine holds them."""
    return "\n".join(render.render_for_tests(name) for name in render.policy_names())


def role_arn(role: str, *, session: str | None = None, account: str = render.TEST_ACCOUNT) -> str:
    return f"arn:aws:sts::{account}:assumed-role/{role}" + (f"/{session}" if session else "")


def ask(principal_arn: str, action: str, arguments: dict, *, gateway_arn: str = render.TEST_GATEWAY_ARN) -> tuple[bool, list[str]]:
    """(allowed, errors). An error is a condition that did not evaluate, or a request Cedar cannot build."""
    request = {
        "principal": f'AgentCore::IamEntity::"{principal_arn}"',
        "action": f'AgentCore::Action::"{action}"',
        "resource": f'AgentCore::Gateway::"{gateway_arn}"',
        "context": {"input": arguments},
    }
    entities = [{"uid": {"type": "AgentCore::IamEntity", "id": principal_arn}, "attrs": {"id": principal_arn}, "parents": []}]
    result = cedarpy.is_authorized(request, policies(), entities)
    return result.allowed, list(result.diagnostics.errors)


def decide(row: dict, *, session: str | None = None) -> tuple[bool, list[str]]:
    return ask(role_arn(row["principal"], session=session), f"{render.TARGET}___{row['tool']}", row["input"])
