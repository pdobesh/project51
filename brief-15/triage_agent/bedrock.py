"""Converse client: pacing, backoff, recording and replay. Taken from Brief 6 (project50/agent/bedrock.py).

LiveClient and ReplayClient return the same `Call`, so the agent code is identical in both modes.
Every response is redacted before the agent sees it: a live run and its replay process the same text,
and a recording holds nothing that redaction would remove. A replay checks the SHA-256 of every rebuilt
request; a mismatch means that the prompt, the tools or the evidence changed, and that the recording is
stale. boto3 is imported in LiveClient only, so CI never needs it.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from triage_agent.redact import number_text, redact

MIN_INTERVAL_S = 6.5  # the on-demand quota is 10 requests per minute
BACKOFF_S = (1, 2, 4, 8, 16, 32)
KEEP = ("output", "stopReason", "usage", "metrics", "error")
MODEL_ERROR = "ModelErrorException"  # the model wrote an invalid tool call; an answer, not a failure to retry
RETRYABLE = ("ThrottlingException", "ServiceUnavailableException", "InternalServerException", "ModelNotReadyException")


class PromptDrift(Exception):
    """The rebuilt request differs from the recorded one: record again."""


class ReplayExhausted(Exception):
    """The agent asked for more calls than the recording holds."""


class Throttled(Exception):
    """Still throttled after every backoff step."""


@dataclass
class Call:
    response: dict
    latency_ms: int
    request_sha256: str
    timestamp: str
    redactions: dict = field(default_factory=dict)
    throttle_retries: int = 0


def request_sha256(request: dict) -> str:
    canonical = json.dumps(request, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8", "surrogatepass")).hexdigest()  # the model can send half a character


def clean_response(raw: dict) -> tuple[dict, dict]:
    """Keep the documented fields and redact every text in them.

    The model writes the input of a tool call, so its keys and its numbers are model text too: an account ID
    can be a key, or a number without quotes.
    """
    counts: dict[str, int] = {}

    def clean(text: str) -> str:
        text, found = redact(text)
        for kind, n in found.items():
            counts[kind] = counts.get(kind, 0) + n
        return text

    def walk(value):
        if isinstance(value, str):
            return clean(value)
        if isinstance(value, dict):
            return {clean(k): walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            text = number_text(value)
            return clean(text) if redact(text)[1] else value
        return value

    return walk({k: raw[k] for k in KEEP if k in raw}), counts


class Recorder:
    """Writes one JSON file per model call: <run dir>/step<k>.json."""

    def __init__(self, run_dir: Path):
        self.run_dir = Path(run_dir)
        self.steps = 0

    def write(self, call: Call) -> Path:
        self.steps += 1
        self.run_dir.mkdir(parents=True, exist_ok=True)
        path = self.run_dir / f"step{self.steps}.json"
        record = {
            "step": self.steps,
            "request_sha256": call.request_sha256,
            "timestamp": call.timestamp,
            "latency_ms": call.latency_ms,
            "throttle_retries": call.throttle_retries,
            "redactions": call.redactions,
            "response": call.response,
        }
        path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        return path


class LiveClient:
    def __init__(self, profile: str | None, region: str, sleep=time.sleep, clock=time.monotonic, runtime=None):
        if runtime is None:
            import boto3
            from botocore.config import Config

            session = boto3.Session(profile_name=profile, region_name=region)
            config = Config(retries={"total_max_attempts": 1, "mode": "standard"}, connect_timeout=10, read_timeout=120)
            runtime = session.client("bedrock-runtime", config=config)
        self._runtime = runtime
        self._sleep = sleep
        self._clock = clock
        self._last: float | None = None

    def converse(self, request: dict) -> Call:
        if self._last is not None:
            wait = MIN_INTERVAL_S - (self._clock() - self._last)
            if wait > 0:
                self._sleep(wait)
        retries = 0
        try:
            while True:
                started = time.perf_counter()
                try:
                    raw = self._runtime.converse(**request)
                    break
                except Exception as exc:  # botocore ClientError; checked by code to keep boto3 optional
                    error = getattr(exc, "response", {}).get("Error", {})
                    code = error.get("Code")
                    if code == MODEL_ERROR:
                        raw = {"error": {"code": code, "message": str(error.get("Message", ""))}}
                        break
                    if code not in RETRYABLE:
                        raise
                    if retries == len(BACKOFF_S):
                        raise Throttled(f"still {code} after {retries} retries") from exc
                    self._sleep(BACKOFF_S[retries])
                    retries += 1
        finally:
            self._last = self._clock()
        latency = raw.get("metrics", {}).get("latencyMs") or round((time.perf_counter() - started) * 1000)
        response, counts = clean_response(raw)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return Call(response, int(latency), request_sha256(request), stamp, counts, retries)


class ReplayClient:
    def __init__(self, run_dir: Path):
        self.run_dir = Path(run_dir)
        self._steps = sorted(self.run_dir.glob("step*.json"), key=lambda p: int(p.stem[4:]))
        self._next = 0

    @property
    def remaining(self) -> int:
        """Recorded calls the replay has not used: the agent now stops earlier than it did live."""
        return len(self._steps) - self._next

    def converse(self, request: dict) -> Call:
        if self._next >= len(self._steps):
            raise ReplayExhausted(f"{self.run_dir.name}: only {len(self._steps)} recorded calls")
        record = json.loads(self._steps[self._next].read_text(encoding="utf-8"))
        self._next += 1
        digest = request_sha256(request)
        if digest != record["request_sha256"]:
            raise PromptDrift(f"{self.run_dir.name} step {record['step']}: the request changed since the recording; record again")
        return Call(record["response"], record["latency_ms"], digest, record["timestamp"],
                    record.get("redactions", {}), record.get("throttle_retries", 0))
