"""Who answers a tool call. Four backends with one method, call(tool, arguments) -> ToolCall:

    GatewayTools    the gateway rl-data-tools over MCP, signed as a profile. Live runs.
    LocalTools      the real tool function on the DuckDB fixtures with fake AWS clients. No AWS, no gateway:
                    neither IAM nor Cedar decides anything, so it shows how the agent behaves, not who may call.
    RecordingTools  passes calls through and keeps one record per call. A GatewayError is recorded too, as
                    {"tool", "arguments", "gateway_error"}, so that a run it ended can be replayed.
    ReplayTools     serves records in order; the call must be the recorded one, except for session_id, which is
                    new in every run.

A refusal of the gateway is an outcome ("denied"), not an exception: with Cedar in front of the function it is
what an unknown metric gets. GatewayError means the run cannot go on.
"""

from __future__ import annotations

import contextlib
import copy
import io
import time
from typing import Protocol

from agent import gateway_client
from agent.bedrock import PromptDrift, ReplayExhausted
from agent.gateway_client import GatewayError, Refused
from agent.masking import mask, mask_tree
from agent.records import DENIED, DESCRIBE, OK, QUERY, RUN_SQL, ToolCall
from gateway.functions.metric.errors import is_error
from gateway.functions.sql.handler import is_error as is_sql_error

BODY_KEYS = {
    DESCRIBE: {"datasets", "metrics", "dimensions", "semantic_sha256", "serve_release_id"},
    QUERY: {"columns", "rows", "row_count", "limit_reached", "serve_release_id", "evidence_id", "bytes_scanned", "sql", "parameters"},
}
BODY_KEYS[RUN_SQL] = BODY_KEYS[QUERY]
CODE_SET = "session_id"


class ToolBackend(Protocol):
    def call(self, tool: str, arguments: dict) -> ToolCall: ...


def answer_of(tool: str, arguments: dict, body: dict, latency_ms: int) -> ToolCall:
    """The ToolCall of a body the function returned. A body of neither known shape is a GatewayError."""
    if (is_sql_error if tool == RUN_SQL else is_error)(body):
        return ToolCall(tool, arguments, f"error:{body['error']}", body, None, latency_ms)
    if not BODY_KEYS[tool] <= set(body):
        raise GatewayError(f"{tool} answered with the keys {sorted(body)}")
    return ToolCall(tool, arguments, OK, body, None, latency_ms)


class GatewayTools:
    """A context manager: one connection for a run or for an evaluation. The MCP client is asynchronous; a
    blocking portal runs it in its own thread, so the callers stay synchronous."""

    def __init__(self, endpoint: str | None, profile: str, *, free_sql: bool = False):
        self.endpoint = gateway_client.check_endpoint(endpoint)
        self.profile, self.free_sql = profile, free_sql
        self._stack: contextlib.ExitStack | None = None

    def __enter__(self) -> GatewayTools:
        try:
            self._open()
        except (GatewayError, ValueError):
            raise
        except Exception as exc:  # noqa: BLE001 - the MCP transport raises its network error in an ExceptionGroup
            raise _lost(exc) from None
        return self

    def _open(self) -> None:
        from anyio.from_thread import start_blocking_portal

        with contextlib.ExitStack() as stack:
            self._portal = stack.enter_context(start_blocking_portal())
            connection = self._portal.wrap_async_context_manager(gateway_client.connect(self.endpoint, self.profile))
            self._client = stack.enter_context(connection)
            served = {tool.name for tool in self._portal.call(self._client.list_tools).tools}
            missing = set(gateway_client.expected_tools(self.free_sql)) - served
            if missing:  # more tools than ours are fine: Brief 15 adds its own to the same gateway
                raise GatewayError(f"the gateway does not serve {sorted(missing)} to {self.profile}")
            self._stack = stack.pop_all()

    def __exit__(self, *exc_info) -> None:
        if self._stack is not None:
            stack, self._stack = self._stack, None
            # A transport that failed raises its error again here, in an ExceptionGroup that would replace the
            # exception on its way out. The call that hit it has raised already, and nothing is left to save.
            with contextlib.suppress(Exception):
                stack.close()

    def call(self, tool: str, arguments: dict) -> ToolCall:
        started = time.perf_counter()

        def spent() -> int:
            return round((time.perf_counter() - started) * 1000)

        try:
            try:
                result = self._portal.call(self._client.call_tool, gateway_client.wire_name(tool), arguments)
            except Exception as exc:  # noqa: BLE001 - a JSON-RPC error arrives wrapped; anything else ends the run
                raise (gateway_client.refusal_of(exc) or _lost(exc)) from None
            return answer_of(tool, arguments, mask_tree(gateway_client.read_result(result)), spent())
        except Refused as refused:
            return ToolCall(tool, arguments, DENIED, None, str(refused), spent())


def _lost(exc: BaseException) -> GatewayError:
    """A connection that failed. Only the class of the error: its text can name the endpoint or the account."""
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    return GatewayError(f"the connection to the gateway failed: {type(exc).__name__}")


class LocalTools:
    def __init__(self, world=None):
        if world is None:
            from gateway.tests.fakes import SqlWorld
            from semantic import fixture_db
            from semantic import model as semantic_model

            model = semantic_model.load()
            world = SqlWorld(model, fixture_db.connect(model))
        self._world = world

    def call(self, tool: str, arguments: dict) -> ToolCall:
        with contextlib.redirect_stdout(io.StringIO()):  # the function prints its log line
            body = self._world.call(tool, copy.deepcopy(arguments))
        return answer_of(tool, arguments, body, 0)


class RecordingTools:
    def __init__(self, inner: ToolBackend):
        self.inner = inner
        self.records: list[dict] = []

    def call(self, tool: str, arguments: dict) -> ToolCall:
        try:
            call = self.inner.call(tool, arguments)
        except GatewayError as exc:
            self.records.append({"tool": tool, "arguments": copy.deepcopy(arguments), "gateway_error": mask(str(exc))})
            raise
        self.records.append(copy.deepcopy(call.as_dict()))
        return call


class ReplayTools:
    def __init__(self, records: list[dict]):
        self._records = list(records)
        self._next = 0

    @property
    def remaining(self) -> int:
        return len(self._records) - self._next

    def call(self, tool: str, arguments: dict) -> ToolCall:
        if self._next == len(self._records):
            raise ReplayExhausted(f"only {len(self._records)} tool calls were recorded")
        record = self._records[self._next]
        self._next += 1
        if (tool, _without_session(arguments)) != (record["tool"], _without_session(record["arguments"])):
            raise PromptDrift(f"tool call {self._next} is not the recorded one: record again")
        if "gateway_error" in record:
            raise GatewayError(record["gateway_error"])
        return ToolCall(**copy.deepcopy(record))


def _without_session(arguments: dict) -> dict:
    return {name: value for name, value in arguments.items() if name != CODE_SET}
