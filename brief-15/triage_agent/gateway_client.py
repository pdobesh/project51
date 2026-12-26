"""The evidence tools through the gateway rl-data-tools: MCP signed with SigV4 (docs/interfaces.md, section 8).

    with GatewayService(endpoint, profile) as service:
        run_agent(client, batch_id, service)

The pattern is ../brief-14/agent/gateway_client.py. That module is asynchronous and the loop here is not, so one
thread holds one connection from the start of a run to its end.

What a call can come back with:
    a body of the tool function            returned, after a check of its shape
    a refusal by policy or by the schema   {"error": "denied", "retryable": false}: the model may ask something else
    anything else                          GatewayError. It ends the run, and its text is masked: IAM said no, the
                                           connection is gone, or the answer is not one of the function

IAM and Cedar share the JSON-RPC code -32002, so a refusal is told by its text (../brief-14/docs/reference-agentcore.md,
section 2). What the gateway answers to an argument of another type, or to a tool it does not have, nobody has seen
yet. The code -32602 and the word "validation" are the likely forms and count as the schema; an unexpected form ends the
run instead of being taken for a refusal.

The endpoint must be the gateway rl-data-tools in eu-north-1, so a signed request goes nowhere else. No message here
holds it. boto3, httpx2, mcp and mcp_proxy_for_aws are imported where they are used: CI has none of them.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import json
import logging
import re
import threading
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import Any

from triage_agent.redact import number_text, redact, redact_text
from triage_tools import schema
from triage_tools.service import ARGUMENTS, RETRYABLE

REGION = "eu-north-1"
SERVICE = "bedrock-agentcore"
GATEWAY = "rl-data-tools"
ENDPOINT_ENV = "RL_DATA_GATEWAY_URL"  # the variable of Brief 14: it is the same gateway
ENDPOINT = re.compile(rf"https://{GATEWAY}-[a-z0-9]{{10}}\.gateway\.bedrock-agentcore\.{REGION}\.amazonaws\.com/mcp")

POLICY, SCHEMA, IAM, OTHER = "policy", "schema", "iam", "other"
INVALID_PARAMS = -32602
DENIED = {"error": "denied", "retryable": False}

OPEN_S = 60
CALL_S = 90  # the function has 60 seconds
CLOSE_S = 10


class GatewayError(Exception):
    """The run cannot go on. The text is masked."""


class Refused(Exception):
    """The gateway said no before the function was called. str() is its masked text."""

    def __init__(self, text: str, code: int | None = None):
        super().__init__(line(text))
        self.kind = refusal_kind(text, code)


# --- masking ------------------------------------------------------------------------------------------

# What redact.py has no rule for, because a model never sees it: names of people and the random part of an ID. They
# go first, since a session name can be an e-mail address. A query ID stays: it is evidence.
_NAMES = (
    (re.compile(r"(\bassumed-role/[\w+=,.@-]+)/[\w+=,.@-]+"), r"\1/<session>"),
    (re.compile(r"(\barn:aws:iam::[^:\s]*:user)/[\w+=,.@/-]+"), r"\1/<user>"),
    (re.compile(r"(?i)([\\/](?:users|home)[\\/]+)[^\\/\r\n\"'<>|:*?]+"), r"\1<user>"),
    (re.compile(rf"\b({GATEWAY})-[a-z0-9]{{10}}\b"), r"\1-<suffix>"),
    (re.compile(r"\b(rl_data_tools|(?:evidence|metric)_[a-z_]+)-[a-z0-9_]{10}\b"), r"\1-<suffix>"),
)


def mask(text: str) -> str:
    for pattern, replacement in _NAMES:
        text = pattern.sub(replacement, text)
    return redact_text(text)


def mask_tree(value: object) -> object:
    """The same value with every text masked, keys included, and a number that is an account ID too."""
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, dict):
        return {mask_tree(key): mask_tree(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_tree(item) for item in value]
    if isinstance(value, (int, float)) and not isinstance(value, bool) and redact(number_text(value))[1]:
        return mask(number_text(value))
    return value


def line(text: str) -> str:
    """One masked line. Mask first and cut afterwards: half an account ID no longer looks like one."""
    return mask("".join(char if char.isprintable() else " " for char in text))[:500]


# --- what an answer means -------------------------------------------------------------------------------


def refusal_kind(text: str, code: int | None = None) -> str:
    if "Authorization error" in text:
        return IAM
    if "Tool Execution Denied" in text:
        return POLICY
    if code == INVALID_PARAMS or "validation" in text.lower() or "Missing required field" in text or "unknown tool" in text.lower():
        return SCHEMA
    return OTHER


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


def reason(exc: BaseException) -> str:
    """What went wrong, in one masked line. The MCP client wraps an error in exception groups."""
    first = exc
    while isinstance(first, BaseExceptionGroup):
        first = first.exceptions[0]
    if isinstance(first, (GatewayError, Refused)):
        return str(first)
    error = rpc_error(exc)
    return line(f"JSON-RPC error {error[0]}: {error[1]}" if error else f"{type(first).__name__}: {first}")


def body_of(result: Any) -> dict:
    """The function's body from an MCP CallToolResult: structured content, or one JSON text."""
    texts = [block.text for block in result.content if getattr(block, "type", None) == "text"]
    if getattr(result, "is_error", False):
        raise Refused(" ".join(texts))
    body = getattr(result, "structured_content", None)
    if not (isinstance(body, dict) and body):
        try:
            (text,) = texts
            body = json.loads(text)
        except ValueError:
            raise GatewayError(f"expected one JSON text, got {len(texts)} text blocks") from None
    return checked(body)


def checked(body: object) -> dict:
    """A result has an evidence ID, an error has a known code. The loop would take anything else for evidence."""
    if isinstance(body, dict):
        code, evidence_id = body.get("error"), body.get("evidence_id")
        if isinstance(code, str) and code in RETRYABLE and body.get("retryable") is RETRYABLE[code]:
            return body
        if "error" not in body and isinstance(evidence_id, str) and evidence_id.startswith("ev:"):
            return body
    raise GatewayError("the answer is neither a result with an evidence ID nor an error of the function")


# --- the connection ---------------------------------------------------------------------------------------


def check_endpoint(url: str | None) -> str:
    """The URL, or ValueError. The message never repeats what was given."""
    if not url:
        raise ValueError(f"no endpoint: pass --endpoint or set {ENDPOINT_ENV}")
    if not ENDPOINT.fullmatch(url):
        raise ValueError(f"the endpoint must be https://{GATEWAY}-<id>.gateway.bedrock-agentcore.{REGION}.amazonaws.com/mcp")
    return url


def http_client_factory(cafile: str | None) -> Callable[..., Any]:
    """The factory the MCP SDK calls. TLS uses the ca_bundle of the profile."""
    import ssl

    import httpx2

    def factory(headers: dict[str, str] | None = None, timeout: Any = None, auth: Any = None) -> Any:
        """`timeout` is not taken: the proxy passes its own 30 s, less than the 60 s of the evidence function."""
        given = {name: value for name, value in (("headers", headers), ("auth", auth)) if value is not None}
        verify = ssl.create_default_context(cafile=cafile) if cafile else True
        return httpx2.AsyncClient(timeout=httpx2.Timeout(CALL_S, connect=30.0), verify=verify, **given)

    return factory


@asynccontextmanager
async def connect(endpoint: str, profile: str) -> AsyncIterator[Any]:
    """An entered mcp.Client that signs every request as the profile."""
    import boto3
    import botocore.session
    from mcp import Client
    from mcp_proxy_for_aws.client import aws_iam_streamablehttp_client

    for name in ("asyncio", "httpx2", "mcp", "mcp_proxy_for_aws"):
        # Without any handler Python prints their warnings to stderr, and an HTTP error quotes the endpoint.
        logging.getLogger(name).addHandler(logging.NullHandler())
    core = botocore.session.Session(profile=profile)
    credentials = boto3.Session(botocore_session=core, region_name=REGION).get_credentials()
    if credentials is None:
        raise GatewayError("the profile has no credentials")
    transport = aws_iam_streamablehttp_client(
        check_endpoint(endpoint),
        aws_service=SERVICE,
        aws_region=REGION,
        credentials=credentials,
        httpx_client_factory=http_client_factory(core.get_config_variable("ca_bundle")),
    )
    async with Client(transport, mode="legacy") as client:
        yield client


async def call_tool(client: Any, tool: str, arguments: dict) -> dict:
    """The checked body of one call. Raises Refused or GatewayError and nothing else."""
    try:
        result = await asyncio.wait_for(client.call_tool(f"{schema.TARGET}___{tool}", arguments), CALL_S)
    except Exception as exc:  # noqa: BLE001 - a refusal arrives wrapped, and any other text can hold the endpoint
        error = rpc_error(exc)
        if error:
            raise Refused(f"JSON-RPC error {error[0]}: {error[1]}", error[0]) from None
        raise GatewayError(reason(exc)) from None
    return body_of(result)


def _signature(input_schema: dict) -> tuple[dict, set]:
    """What a call depends on: the arguments, their types, and which are required. The descriptions do not count,
    because the model reads the committed ones (data_triage.tool_specs), not those of the gateway."""
    properties = input_schema.get("properties") or {}
    return {name: spec.get("type") for name, spec in properties.items()}, set(input_schema.get("required") or [])


async def check_tools(client: Any) -> None:
    """Our five tools with the committed schema, or GatewayError. Other tools are fine: Brief 14 has its own there."""
    served, cursor = {}, None
    while True:
        page = await client.list_tools(cursor=cursor)
        served.update({tool.name: tool.input_schema for tool in page.tools})
        cursor = page.next_cursor
        if not cursor:
            break
    wanted = {f"{schema.TARGET}___{tool['name']}": tool["inputSchema"] for tool in schema.TOOLS}
    missing = sorted(set(wanted) - set(served))
    if missing:
        raise GatewayError(f"the gateway does not offer this caller {', '.join(missing)}")
    other = [name for name in wanted if _signature(served[name]) != _signature(wanted[name])]
    if other:
        raise GatewayError(f"the gateway has another input schema than gateway/tools.schema.json for {', '.join(other)}")


class GatewayService:
    """call() of triage_tools.service.EvidenceService, answered by the live gateway. Used in a `with` block.

    The MCP client has to be closed by the task that opened it, so one task in a thread of its own holds the connection.
    Opening, every call and closing have a time limit. When the block is left, for whatever reason, the task leaves the
    connection and the thread ends. A failure while closing is not reported: the run already has its answers.
    """

    def __init__(self, endpoint: str | None, profile: str, *, connection: Callable[[str, str], Any] = connect):
        self._endpoint = check_endpoint(endpoint)
        self._profile = profile
        self._connection = connection
        self._client: Any = None

    async def _serve(self, opened: concurrent.futures.Future) -> None:
        loop, leave = asyncio.get_running_loop(), asyncio.Event()
        async with asyncio.timeout(OPEN_S) as limit, self._connection(self._endpoint, self._profile) as client:
            await check_tools(client)
            limit.reschedule(None)
            opened.set_result((loop, leave, client))
            await leave.wait()
            limit.reschedule(loop.time() + CLOSE_S)

    def _hold(self, opened: concurrent.futures.Future) -> None:
        try:
            asyncio.run(self._serve(opened))  # it also cancels a call that is still waiting
        except BaseException as exc:  # noqa: BLE001 - what leaves a thread is printed with its traceback, unmasked
            if not opened.done():
                opened.set_exception(GatewayError(reason(exc)))
        finally:
            self._ended.set_result(None)

    def __enter__(self) -> GatewayService:
        opened: concurrent.futures.Future = concurrent.futures.Future()
        self._ended: concurrent.futures.Future = concurrent.futures.Future()
        self._thread = threading.Thread(target=self._hold, args=(opened,), name="gateway", daemon=True)
        self._thread.start()
        try:
            self._loop, self._leave, self._client = opened.result()
        except BaseException:
            opened.cancel()  # interrupted while it opens: the task finds nobody waiting, and closes
            self._thread.join(CLOSE_S)
            raise
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._client = None
        with contextlib.suppress(RuntimeError):  # the connection was lost and its loop has ended
            self._loop.call_soon_threadsafe(self._leave.set)
        self._thread.join(2 * CLOSE_S)

    def _wait(self, work: Coroutine) -> dict:
        lost = GatewayError("the connection to the gateway was lost")
        try:
            future = asyncio.run_coroutine_threadsafe(work, self._loop)
        except RuntimeError:  # the loop is closed
            work.close()
            raise lost from None
        # A loop that is just ending can take a call and never run it, so the end of the thread counts as an answer too.
        concurrent.futures.wait([future, self._ended], return_when=concurrent.futures.FIRST_COMPLETED)
        if future.cancelled() or not future.done():
            work.close()
            raise lost
        return future.result()

    def call(self, tool: str, arguments: dict) -> dict:
        if self._client is None:
            raise GatewayError("the gateway is not connected: use GatewayService in a with block")
        if not isinstance(arguments, dict):  # MCP cannot carry it; the function would answer the same
            return {"error": "invalid_arguments", "retryable": False, "arguments": list(ARGUMENTS.get(tool, ()))}
        try:
            return self._wait(call_tool(self._client, tool, arguments))
        except Refused as refused:
            if refused.kind in (POLICY, SCHEMA):
                return dict(DENIED)
            raise GatewayError(str(refused)) from None
