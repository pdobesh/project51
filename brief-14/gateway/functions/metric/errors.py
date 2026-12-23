"""Expected errors of the metric tool function (brief: "Errors are JSON bodies with error and retryable").

A tool answers an expected failure with {"error": <code>, "retryable": <bool>} plus, for some codes, data
the caller may use (an unknown metric comes with the defined metrics). It never raises for an expected
failure and never puts an exception text into a body: the gateway log stores every body, and an AWS
error text holds the account ID.

The codes are a closed set: the compiler's (semantic.compile.CODES, none of them retryable) and the
function's own below. A code outside the set is a bug and raises.
"""

from __future__ import annotations

from semantic.compile import CODES as COMPILER_CODES

DISABLED = "agent disabled"  # the wording of the brief

RETRYABLE = {
    **{code: False for code in COMPILER_CODES},
    DISABLED: False,              # /rl/data/agent/enabled is not "true", or cannot be read
    "unknown_tool": False,        # the gateway asked for a tool this function does not serve
    "bad_session": False,         # session_id is missing or not 8 to 64 of A-Z a-z 0-9 _ -
    "budget_exhausted": False,    # the session (or the day) has used its queries or its bytes; detail: limit
    "scan_limit_exceeded": False, # the workgroup cancelled the query at its per-query scan limit
    "query_failed": False,        # Athena failed the query for another reason
    "release_unknown": True,      # the release record cannot be read, so a result could not be pinned
    "timeout": True,              # the query did not finish in time and was stopped
    "unavailable": True,          # Athena, DynamoDB or SSM failed for a reason that may pass
}
# Detail keys a body may carry next to error and retryable. Lists of names and numbers only.
DETAIL_KEYS = frozenset({"metrics", "dimensions", "filters", "values", "arguments", "argument", "filter", "max_rows", "max_range_days", "limit"})


class ToolError(Exception):
    def __init__(self, code: str, detail: dict | None = None):
        if code not in RETRYABLE:
            raise ValueError(f"unknown tool error code: {code!r}")
        detail = detail or {}
        if set(detail) - DETAIL_KEYS:
            raise ValueError(f"unknown detail keys: {sorted(set(detail) - DETAIL_KEYS)}")
        super().__init__(code)
        self.code = code
        self.detail = detail

    def body(self) -> dict:
        return {"error": self.code, "retryable": RETRYABLE[self.code], **self.detail}


def is_error(body: object) -> bool:
    return (
        isinstance(body, dict)
        and body.get("error") in RETRYABLE
        and body.get("retryable") is RETRYABLE[body["error"]]
        and set(body) - {"error", "retryable"} <= DETAIL_KEYS
    )
