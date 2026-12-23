"""The switch and the release record: two SSM parameters, read on every call with a short cache (brief:
"read on every call with a cache of at most 10 seconds"; PLAN.md decisions D9 and D11).

    /rl/data/agent/enabled   the tool works only while the value is exactly "true"
    /rl/data/serve/release   JSON written by the dbt deployment: {"serve_release_id": "...", "snapshots": {table: id}}

Both come from one GetParameters call. The cache holds the last answer for CACHE_SECONDS, also when the
answer was a failure, so a broken SSM is asked at most once per window.

Fail closed: if the call fails, or the switch parameter is missing or holds anything but "true", the
answer is disabled. A release record that is missing or malformed does not disable the tool, but
query_metric refuses to run without it (release_unknown), because a result without a release ID cannot
be compared with a pinned gold result.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

ENABLED_PARAMETER = "/rl/data/agent/enabled"
RELEASE_PARAMETER = "/rl/data/serve/release"
CACHE_SECONDS = 10.0
RELEASE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")


@dataclass(frozen=True)
class State:
    enabled: bool
    release_id: str | None


class Switch:
    def __init__(self, client: Callable[[], object], clock: Callable[[], float] = time.monotonic):
        self._client = client  # a function that returns the SSM client, so boto3 loads on first use
        self._clock = clock
        self._state: State | None = None
        self._read_at = 0.0

    def state(self) -> State:
        now = self._clock()
        if self._state is None or now - self._read_at >= CACHE_SECONDS:
            self._state = self._read()
            self._read_at = now
        return self._state

    def _read(self) -> State:
        try:
            response = self._client().get_parameters(Names=[ENABLED_PARAMETER, RELEASE_PARAMETER])
            values = {item["Name"]: item["Value"] for item in response["Parameters"]}
        except Exception:  # noqa: BLE001 - any failure to read means disabled; the reason is not needed to decide
            return State(enabled=False, release_id=None)
        return State(enabled=values.get(ENABLED_PARAMETER) == "true", release_id=_release_id(values.get(RELEASE_PARAMETER)))


def _release_id(text: str | None) -> str | None:
    try:
        record = json.loads(text) if text else None
    except ValueError:
        return None
    value = record.get("serve_release_id") if isinstance(record, dict) else None
    return value if isinstance(value, str) and RELEASE_ID.fullmatch(value) else None
