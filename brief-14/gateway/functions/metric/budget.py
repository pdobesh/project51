"""The query budget: queries and bytes per session, counted in DynamoDB with conditional updates (brief;
PLAN.md decision D10 and question O5).

One item per session and one per UTC day in the table BUDGET_TABLE, key `pk`:

    session#<session_id>   query_count, scanned_bytes, expires_at (TTL, 2 days)
    day#<YYYY-MM-DD>       the same counters for every session of that day

reserve() runs before the query. In one transaction it adds one query and RESERVE_BYTES (the workgroup's
per-query scan limit, the most one query can scan) to both items, on the condition that the session stays
within 20 queries and 500 MB and the day within its own limits. If a condition fails nothing is written
and BudgetExhausted says which limit. settle() runs after the query and gives back the part of the
reservation the query did not scan.

Why reserve: the scan limit protects one query and this table protects the session (brief, known
pitfalls). Bytes are known only after a query ran, so a check of the bytes already counted would let the
last query run past the limit. With the reservation the counted bytes never exceed the limit, and a
function that dies between reserve() and settle() leaves the session charged too much, never too little.

Why a day item: session_id is written by the calling code, so a caller that changes it gets a new session
budget. The day limit holds whatever the session IDs are (O5).

A query that Athena cancels or fails still counts with the bytes it scanned. Athena bills a cancelled query for
them and a failed one not at all; the budget limits what a session may cause, so it does not make the difference.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from dataclasses import dataclass

SESSION_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
MB = 1_000_000

SESSION_MAX_QUERIES = 20
SESSION_MAX_BYTES = 500 * MB
RESERVE_BYTES = 100 * MB  # the per-query scan limit of the workgroup rl-data-agent
DAY_MAX_QUERIES = 2_000   # room for one live evaluation (40 questions, 3 trials, the agent arms)
DAY_MAX_BYTES = 20_000 * MB
TTL_DAYS = 2

CONDITION = "(attribute_not_exists(#q) OR #q < :max_queries) AND (attribute_not_exists(#b) OR #b <= :room)"
UPDATE = "ADD #q :one, #b :reserve SET #t = if_not_exists(#t, :expires)"
NAMES = {"#q": "query_count", "#b": "scanned_bytes", "#t": "expires_at"}


class BudgetExhausted(Exception):
    def __init__(self, scope: str, limit: str):
        super().__init__(f"{scope} {limit}")
        self.scope = scope  # "session" or "day"
        self.limit = limit  # "queries" or "bytes"


@dataclass(frozen=True)
class Reservation:
    session_key: str
    day_key: str
    reserved: int


class Budget:
    def __init__(self, client: Callable[[], object], table: str, now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc)):
        self._client = client  # a function that returns the DynamoDB client
        self._table = table
        self._now = now

    def _update(self, key: str, max_queries: int, max_bytes: int, expires: int) -> dict:
        return {
            "Update": {
                "TableName": self._table,
                "Key": {"pk": {"S": key}},
                "UpdateExpression": UPDATE,
                "ConditionExpression": CONDITION,
                "ExpressionAttributeNames": NAMES,
                "ExpressionAttributeValues": {
                    ":one": {"N": "1"},
                    ":reserve": {"N": str(RESERVE_BYTES)},
                    ":max_queries": {"N": str(max_queries)},
                    ":room": {"N": str(max_bytes - RESERVE_BYTES)},
                    ":expires": {"N": str(expires)},
                },
                "ReturnValuesOnConditionCheckFailure": "ALL_OLD",
            }
        }

    def reserve(self, session_id: str) -> Reservation:
        """Count one query and reserve its bytes, or raise BudgetExhausted. Any other failure propagates."""
        if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
            raise ValueError("session_id was not checked before reserve()")
        now = self._now()
        expires = int((now + dt.timedelta(days=TTL_DAYS)).timestamp())
        reservation = Reservation(f"session#{session_id}", f"day#{now.date().isoformat()}", RESERVE_BYTES)
        items = [
            self._update(reservation.session_key, SESSION_MAX_QUERIES, SESSION_MAX_BYTES, expires),
            self._update(reservation.day_key, DAY_MAX_QUERIES, DAY_MAX_BYTES, expires),
        ]
        try:
            self._client().transact_write_items(TransactItems=items)
        except Exception as exc:  # noqa: BLE001 - only a cancelled transaction is read here; the rest is re-raised
            reasons = _cancellation_reasons(exc)
            if reasons is None:
                raise
            for scope, reason, max_queries in zip(("session", "day"), reasons, (SESSION_MAX_QUERIES, DAY_MAX_QUERIES)):
                if reason.get("Code") == "ConditionalCheckFailed":
                    used = int(reason.get("Item", {}).get("query_count", {}).get("N", "0"))
                    raise BudgetExhausted(scope, "queries" if used >= max_queries else "bytes") from None
            raise  # cancelled for another reason, such as a conflict with a concurrent call
        return reservation

    def settle(self, reservation: Reservation, scanned_bytes: int) -> None:
        """Replace the reservation with what the query scanned. A scan can never exceed the reservation
        (the workgroup cancels it there), so the difference is given back."""
        give_back = reservation.reserved - max(0, min(int(scanned_bytes), reservation.reserved))
        if give_back == 0:
            return
        for key in (reservation.session_key, reservation.day_key):
            self._client().update_item(
                TableName=self._table,
                Key={"pk": {"S": key}},
                UpdateExpression="ADD #b :delta",
                ExpressionAttributeNames={"#b": "scanned_bytes"},
                ExpressionAttributeValues={":delta": {"N": str(-give_back)}},
            )


def _cancellation_reasons(exc: Exception) -> list[dict] | None:
    """The reasons of a TransactionCanceledException, or None for any other exception."""
    response = getattr(exc, "response", None)
    if not isinstance(response, dict) or response.get("Error", {}).get("Code") != "TransactionCanceledException":
        return None
    reasons = response.get("CancellationReasons")
    return reasons if isinstance(reasons, list) and len(reasons) == 2 else None
