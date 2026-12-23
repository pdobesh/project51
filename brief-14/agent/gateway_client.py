"""MCP over the data gateway, signed with SigV4 through mcp-proxy-for-aws (from project50, agent/mcp_client.py).

The endpoint comes from --endpoint or RL_DATA_GATEWAY_URL and is never in Git. It must be the gateway
rl-data-tools in eu-north-1, so a signed request goes nowhere else. TLS uses the profile's ca_bundle.

What a call can come back with:
    a body of the tool function          read_result() returns it
    a refusal of the gateway             Refused, with the masked text and its kind (below)
    anything else                        GatewayError, which ends a run

refusal_kind() tells the refusals apart by their text, because IAM and Cedar share the JSON-RPC code -32002
(docs/reference-agentcore.md, section 2). A missing required argument is a "schema" refusal in LOG_ONLY and a
"policy" refusal in ENFORCE; both were seen live in Briefs 6 and 7.

boto3, httpx2, mcp and mcp_proxy_for_aws are imported where they are used: CI has none of them.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from agent.masking import mask
from agent.records import DESCRIBE, QUERY, RUN_SQL

REGION = "eu-north-1"
SERVICE = "bedrock-agentcore"
ENDPOINT_ENV = "RL_DATA_GATEWAY_URL"
GATEWAY = "rl-data-tools"
TARGETS = {DESCRIBE: "metric", QUERY: "metric", RUN_SQL: "sql"}
ENDPOINT = re.compile(rf"https://{GATEWAY}-[a-z0-9]{{10}}\.gateway\.bedrock-agentcore\.{REGION}\.amazonaws\.com/mcp")
TOOLS_SCHEMA = Path(__file__).resolve().parents[1] / "gateway" / "tools.schema.json"
# The one MCP version the gateway serves (project46, decision T2).
MCP_VERSION = "2025-11-25"
IAM_REFUSED = (401, 403)
DENIED_CODE = -32002


class GatewayError(Exception):
    """The gateway gave neither a body of the function nor a refusal. The text is masked."""


class Refused(Exception):
    """The gateway refused the call. str() is its masked text."""

    @property
    def kind(self) -> str:
        return refusal_kind(str(self))


def refusal_kind(text: str) -> str:
    if "Tool Execution Denied" in text:
        return "policy"
    # Any validation error is about the arguments, so it is the caller's to correct. What the gateway says to a
    # wrong type is not known yet; as a GatewayError it would stop every evaluation at the same question.
    if "validation" in text.lower() or "Missing required field" in text:
        return "schema"
    if "Authorization error" in text:
        return "iam"
    return "other"


def check_endpoint(url: str | None) -> str:
    if not url:
        raise ValueError(f"no endpoint: pass --endpoint or set {ENDPOINT_ENV}")
    if not ENDPOINT.fullmatch(url):
        raise ValueError(f"the endpoint must be https://{GATEWAY}-<id>.gateway.bedrock-agentcore.{REGION}.amazonaws.com/mcp")
    return url


def wire_name(tool: str) -> str:
    """The name MCP and Cedar know a tool by."""
    return f"{TARGETS[tool]}___{tool}"


def expected_tools(free_sql: bool = False) -> list[str]:
    """What the gateway must serve: the tools of the agent, or what arm F uses (the description tells the release)."""
    if free_sql:
        return sorted(map(wire_name, (DESCRIBE, RUN_SQL)))
    return sorted(wire_name(tool["name"]) for tool in json.loads(TOOLS_SCHEMA.read_text(encoding="utf-8"))["tools"])


def read_result(result: Any) -> dict:
    """The function's body from an MCP CallToolResult: structured content, or one JSON text."""
    texts = [block.text for block in result.content if getattr(block, "type", None) == "text"]
    if getattr(result, "is_error", False):
        refused = Refused(mask(" ".join(texts))[:500])
        if refused.kind == "other":
            raise GatewayError(str(refused))
        raise refused
    body = getattr(result, "structured_content", None)
    if not (isinstance(body, dict) and body):
        try:
            (text,) = texts
            body = json.loads(text)
        except ValueError:
            raise GatewayError(f"expected one JSON text, got {len(texts)} text blocks") from None
    if not isinstance(body, dict):
        raise GatewayError("the result is not a JSON object")
    return body


def rpc_error(exc: BaseException) -> tuple[int, str] | None:
    """(code, message) of the first JSON-RPC error in exc, its exception groups or causes."""
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        code, message = getattr(current, "code", None), getattr(current, "message", None)
        if isinstance(code, int) and isinstance(message, str):
            return code, message
        stack.extend(getattr(current, "exceptions", ()) or ())
        stack.extend(error for error in (current.__cause__, current.__context__) if error is not None)
    return None


def refusal_of(exc: BaseException) -> Refused | GatewayError | None:
    """What a raised call means: a refusal, another JSON-RPC error, or None for anything else."""
    error = rpc_error(exc)
    if error is None:
        return None
    refused = Refused(mask(f"JSON-RPC error {error[0]}: {error[1]}")[:500])
    return refused if error[0] == DENIED_CODE or refused.kind != "other" else GatewayError(str(refused))


def http_client_factory(cafile: str | None, refused: list[int] | None = None) -> Callable[..., Any]:
    """The factory the MCP SDK calls. With `refused`, the status of every 401 or 403 is appended to it: the
    SDK's exception keeps only the JSON-RPC error, and the status is what tells an IAM refusal."""
    import ssl

    import httpx2

    async def record(response: Any) -> None:
        if refused is not None and response.status_code in IAM_REFUSED:
            refused.append(response.status_code)

    def factory(headers: dict[str, str] | None = None, timeout: Any = None, auth: Any = None) -> Any:
        given = {name: value for name, value in (("headers", headers), ("auth", auth)) if value is not None}
        return httpx2.AsyncClient(
            timeout=timeout or httpx2.Timeout(30.0, read=300.0),
            verify=ssl.create_default_context(cafile=cafile) if cafile else True,
            event_hooks={"response": [record]},
            **given,
        )

    return factory


@asynccontextmanager
async def connect(endpoint: str, profile: str, refused: list[int] | None = None) -> AsyncIterator[Any]:
    """An entered mcp.Client that signs every request as the profile."""
    import boto3
    import botocore.session
    from mcp import Client
    from mcp_proxy_for_aws.client import aws_iam_streamablehttp_client

    core = botocore.session.Session(profile=profile)
    credentials = boto3.Session(botocore_session=core, region_name=REGION).get_credentials()
    if credentials is None:
        raise ValueError(f"profile {profile} has no credentials")
    transport = aws_iam_streamablehttp_client(
        check_endpoint(endpoint),
        aws_service=SERVICE,
        aws_region=REGION,
        credentials=credentials,
        httpx_client_factory=http_client_factory(core.get_config_variable("ca_bundle"), refused),
    )
    async with Client(transport, mode="legacy") as client:
        yield client
