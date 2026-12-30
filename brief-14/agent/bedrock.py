"""The Converse client of the agent: live, recorded and replayed (from project50, agent/bedrock.py).

    LiveClient     one call at a time, at least 6.5 s apart: the on-demand quota is 10 requests per minute.
                   The errors of RETRYABLE and the network errors of TRANSPORT are retried after 1, 2, 4, 8,
                   16 and 32 s; none brings a model answer here, so a retry changes no result. A failed attempt
                   reports no usage either: tokens that the service may have spent on it (after a read timeout
                   or a closed connection) are in no count of ours. ModelErrorException (the
                   model wrote an invalid tool call) is neither retried nor raised: it comes back as a response
                   that holds only `error`, is recorded like any other, and ends the run as model_error.
    RecordingClient  passes calls through and keeps one record per call.
    ReplayClient   serves records in order. Every rebuilt request must have the SHA-256 that was recorded, else
                   PromptDrift: the prompt, the tools or a tool result changed, and the recording is stale.

A response keeps only its documented fields and every string is masked before the agent sees it, so a live run
and its replay process the same text and a recording holds nothing that masking would remove. boto3 is imported
only when LiveClient opens its own connection: CI has none.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import Protocol

from agent.masking import mask_tree

MIN_INTERVAL_S = 6.5
BACKOFF_S = (1, 2, 4, 8, 16, 32)
KEEP = ("output", "stopReason", "usage")
MODEL_ERROR = "ModelErrorException"
RETRYABLE = ("ThrottlingException", "ServiceUnavailableException", "InternalServerException",
             "ModelNotReadyException", "ModelTimeoutException")
# botocore's errors without a response of the service, told by their class names: boto3 is optional.
TRANSPORT = ("SSLError", "EndpointConnectionError", "ConnectionClosedError", "ReadTimeoutError", "ConnectTimeoutError", "ProxyConnectionError")


class PromptDrift(Exception):
    """The rebuilt request differs from the recorded one: record again."""


class ReplayExhausted(Exception):
    """The run asks for more calls than were recorded."""


class Throttled(Exception):
    """Still a retryable error after every backoff step."""


class Unreachable(Exception):
    """Still a network error after every backoff step."""


@dataclass(frozen=True)
class Call:
    response: dict
    latency_ms: int
    request_sha256: str
    throttle_retries: int = 0


class ModelClient(Protocol):
    def converse(self, request: dict) -> Call: ...


def request_sha256(request: dict) -> str:
    canonical = json.dumps(request, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class LiveClient:
    def __init__(self, profile: str, region: str, *, runtime=None, sleep=time.sleep, clock=time.monotonic):
        if runtime is None:
            import boto3
            from botocore.config import Config

            config = Config(retries={"total_max_attempts": 1, "mode": "standard"}, connect_timeout=10, read_timeout=120)
            runtime = boto3.Session(profile_name=profile, region_name=region).client("bedrock-runtime", config=config)
        self._runtime, self._sleep, self._clock = runtime, sleep, clock
        self._last: float | None = None

    def converse(self, request: dict) -> Call:
        if self._last is not None:
            wait = MIN_INTERVAL_S - (self._clock() - self._last)
            if wait > 0:
                self._sleep(wait)
        retries = 0
        try:
            while True:
                started = self._clock()
                try:
                    raw = self._runtime.converse(**request)
                    break
                except Exception as exc:  # noqa: BLE001 - botocore's ClientError, read by its code: boto3 is optional
                    error = (getattr(exc, "response", None) or {}).get("Error", {})
                    code = error.get("Code")
                    if code == MODEL_ERROR:
                        raw = {"error": {"code": code, "message": str(error.get("Message", ""))}}
                        break
                    network = code is None and type(exc).__name__ in TRANSPORT
                    if code not in RETRYABLE and not network:
                        raise
                    if retries == len(BACKOFF_S):
                        given_up = Unreachable if network else Throttled
                        raise given_up(f"still {code or type(exc).__name__} after {retries} retries") from exc
                    self._sleep(BACKOFF_S[retries])
                    retries += 1
        finally:
            self._last = self._clock()
        latency = raw.get("metrics", {}).get("latencyMs") or round((self._last - started) * 1000)
        response = mask_tree({key: raw[key] for key in (*KEEP, "error") if key in raw})
        return Call(response, int(latency), request_sha256(request), retries)


class RecordingClient:
    def __init__(self, inner: ModelClient):
        self.inner = inner
        self.records: list[dict] = []

    def converse(self, request: dict) -> Call:
        call = self.inner.converse(request)
        self.records.append({"request_sha256": call.request_sha256, "latency_ms": call.latency_ms,
                             "throttle_retries": call.throttle_retries, "response": call.response})
        return call


class ReplayClient:
    def __init__(self, records: list[dict]):
        self._records = list(records)
        self._next = 0

    @property
    def remaining(self) -> int:
        """Recorded calls the replay did not use: the run now ends earlier than it did live."""
        return len(self._records) - self._next

    def converse(self, request: dict) -> Call:
        if self._next == len(self._records):
            raise ReplayExhausted(f"only {len(self._records)} model calls were recorded")
        record = self._records[self._next]
        self._next += 1
        digest = request_sha256(request)
        if digest != record["request_sha256"]:
            raise PromptDrift(f"model call {self._next} is not the recorded one: record again")
        return Call(record["response"], record["latency_ms"], digest, record["throttle_retries"])
