"""The offline decision matrix: the layers a call passes, in the order the gateway applies them (PLAN.md A8).

    IAM       does the caller hold bedrock-agentcore:InvokeGateway on this gateway? Read from the golden
              role policies in bootstrap/tests/golden/. A caller with no golden file (claude-ro, an IAM
              user with AWS's ReadOnlyAccess) has no grant.
    schema    is a required argument of the tool schema missing? Brief 6 saw the gateway answer that
              itself, before the policy and the function (project46, docs/observations.md, B6).
    Cedar     the four rendered policies in cedarpy, asked with the request the gateway builds: principal
              AgentCore::IamEntity whose id is the assumed-role ARN, action "<target>___<tool>", the gateway
              as resource, the tool arguments as context.input.
    function  the real tool function (gateway.functions.metric.handler, or sql.handler for run_sql) with the
              fake AWS clients, on the DuckDB fixtures.

decide() returns the layer that decided and the outcome: "allow" (every layer let the call through and
the function returned a result), "deny" (IAM, the schema or Cedar) or "error:<code>" (the function).

Not covered here, by design: the Cedar release inside AgentCore can differ from cedarpy's; the gateway may
check more of the schema than required arguments; and the form of principal.id is taken from what Brief 6
saw. The live matrix is the proof; this one catches mistakes before an apply.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import cedarpy
import yaml

from gateway.functions.sql import tool_schema as sql_tool_schema
from gateway.functions.sql.handler import TOOL as RUN_SQL
from gateway.policies import render
from gateway.tests.fakes import SqlWorld
from semantic import tool_schema
from semantic.model import Model

ROOT = Path(__file__).resolve().parents[2]
MATRIX = Path(__file__).with_name("decision_matrix.yaml")
GOLDEN_ROLES = ROOT / "bootstrap" / "tests" / "golden"
_FILES = [json.loads(path.read_text(encoding="utf-8")) for path in (tool_schema.PATH, sql_tool_schema.PATH)]
SCHEMA = {tool["name"]: tool["inputSchema"] for file in _FILES for tool in file["tools"]}
TARGET = {tool["name"]: file["target"] for file in _FILES for tool in file["tools"]}

ACCOUNT = render.TEST_ACCOUNT
INVOKE = "bedrock-agentcore:InvokeGateway"
SESSION = "matrix-role-session"


def load() -> tuple[dict, list[dict]]:
    document = yaml.safe_load(MATRIX.read_text(encoding="utf-8"))
    return document["base"], document["rows"]


def arguments(row: dict, base: dict) -> dict:
    """The tool arguments of a row: for query_metric the base with the row's changes, for run_sql the session of the
    base and the row's own, else the row's own."""
    under = {"query_metric": base, RUN_SQL: {"session_id": base["session_id"]}}.get(row["tool"], {})
    merged = {**copy.deepcopy(under), **copy.deepcopy(row["input"])}
    for key in row.get("unset", []):
        del merged[key]
    return merged


# --- IAM ----------------------------------------------------------------------------------------


def _list(value: object) -> list:
    return value if isinstance(value, list) else [value]


def _matches(pattern: str, text: str) -> bool:
    """IAM's * (any run of characters); every other character is literal."""
    return re.fullmatch(".*".join(re.escape(part) for part in pattern.split("*")), text) is not None


def iam_allows(role: str, gateway_arn: str = render.TEST_GATEWAY_ARN) -> bool:
    """InvokeGateway on the gateway, from the role's golden inline policies; no golden file means no grant."""
    path = GOLDEN_ROLES / f"{role}.json"
    if not path.is_file():
        return False
    allowed = False
    for policy in json.loads(path.read_text(encoding="utf-8"))["inline_policies"].values():
        for statement in policy["Statement"]:
            text = json.dumps(statement)
            if "NotAction" in statement or "NotResource" in statement or "bedrock-agentcore:*" in text or '"*"' in text:
                raise ValueError(f"{role}: the matrix evaluator does not read a statement of this shape: {statement.get('Sid')}")
            if INVOKE not in _list(statement["Action"]):
                continue
            if "Condition" in statement:
                raise ValueError(f"{role}: the matrix evaluator does not read a Condition on InvokeGateway")
            hit = any(_matches(resource, gateway_arn) for resource in _list(statement["Resource"]))
            if hit and statement["Effect"] == "Deny":
                return False
            allowed = allowed or (hit and statement["Effect"] == "Allow")
    return allowed


# --- the tool schema ------------------------------------------------------------------------------


def schema_allows(tool: str, call: dict) -> bool:
    return all(name in call for name in SCHEMA[tool]["required"])


# --- Cedar --------------------------------------------------------------------------------------


def policies(model: Model) -> str:
    """The rendered policies as one set, the way the one engine holds them."""
    return "\n".join(render.render_for_tests(name, model) for name in render.policy_names())


def principal_id(role: str, with_session: bool) -> str:
    kind = "user" if role == "claude-ro" else "assumed-role"
    return f"arn:aws:sts::{ACCOUNT}:{kind}/{role}" + (f"/{SESSION}" if with_session and kind == "assumed-role" else "")


def cedar_allows(model: Model, role: str, with_session: bool, tool: str, call: dict) -> bool:
    uid = principal_id(role, with_session)
    request = {
        "principal": f'AgentCore::IamEntity::"{uid}"',
        "action": f'AgentCore::Action::"{TARGET[tool]}___{tool}"',
        "resource": f'AgentCore::Gateway::"{render.TEST_GATEWAY_ARN}"',
        "context": {"input": call},
    }
    entities = [{"uid": {"type": "AgentCore::IamEntity", "id": uid}, "attrs": {"id": uid}, "parents": []}]
    result = cedarpy.is_authorized(request, policies(model), entities)
    return result.allowed


def cedar_errors(model: Model, role: str, tool: str, call: dict) -> list:
    """The evaluation errors Cedar reports for a call (a missing attribute, a wrong type)."""
    uid = principal_id(role, False)
    request = {
        "principal": f'AgentCore::IamEntity::"{uid}"',
        "action": f'AgentCore::Action::"{TARGET[tool]}___{tool}"',
        "resource": f'AgentCore::Gateway::"{render.TEST_GATEWAY_ARN}"',
        "context": {"input": call},
    }
    entities = [{"uid": {"type": "AgentCore::IamEntity", "id": uid}, "attrs": {"id": uid}, "parents": []}]
    return list(cedarpy.is_authorized(request, policies(model), entities).diagnostics.errors)


# --- all layers ---------------------------------------------------------------------------------


def function_answer(model: Model, duck, tool: str, call: dict) -> dict:
    return SqlWorld(model, duck).call(tool, call)


def decide(model: Model, duck, row: dict, base: dict, *, with_session: bool = False) -> tuple[str, str]:
    """(layer, outcome) for one row."""
    call = arguments(row, base)
    if not iam_allows(row["principal"]):
        return "iam", "deny"
    if not schema_allows(row["tool"], call):
        return "schema", "deny"
    if not cedar_allows(model, row["principal"], with_session, row["tool"], call):
        return "cedar", "deny"
    body = function_answer(model, duck, row["tool"], call)
    return ("function", f"error:{body['error']}") if "error" in body else ("cedar", "allow")
