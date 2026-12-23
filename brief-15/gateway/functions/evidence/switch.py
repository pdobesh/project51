"""The switch of the data tools, read on every call with a short cache (docs/interfaces.md, section 8).

    /rl/data/agent/enabled   the tools work only while the value is exactly "true"

The same rule as in ../brief-14/gateway/functions/metric/switch.py, without the release record: evidence is not
pinned to a release. The cache holds the last answer for CACHE_SECONDS, also when the answer was a failure, so a
broken SSM is asked at most once per window.

Fail closed: a call that fails, a parameter that is missing, and any other value all mean disabled.
"""

from __future__ import annotations

import time
from collections.abc import Callable

ENABLED_PARAMETER = "/rl/data/agent/enabled"
CACHE_SECONDS = 10.0


class Switch:
    def __init__(self, client: Callable[[], object], clock: Callable[[], float] = time.monotonic):
        self._client = client  # a function that returns the SSM client, so boto3 loads on first use
        self._clock = clock
        self._enabled = False
        self._read_at: float | None = None

    def enabled(self) -> bool:
        now = self._clock()  # before the read: the answer is never older than the window
        if self._read_at is None or now - self._read_at >= CACHE_SECONDS:
            self._enabled = self._read()
            self._read_at = now
        return self._enabled

    def _read(self) -> bool:
        try:
            # GetParameters and not GetParameter: the role allows this one only.
            response = self._client().get_parameters(Names=[ENABLED_PARAMETER])
            return {item["Name"]: item["Value"] for item in response["Parameters"]}.get(ENABLED_PARAMETER) == "true"
        except Exception:  # noqa: BLE001 - whatever failed, the tools stay off; the reason does not change that
            return False
