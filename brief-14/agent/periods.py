"""The periods a question may mean, computed from the day it is asked (Brief 14, PLAN.md D12).

    compute("2026-12-21")   the periods, each with its first and last day, both inclusive as in query_metric
    render("2026-12-21")    the same as text, one line per period, for the task the model gets

The model does no date arithmetic: it copies start and end from this list. The rules:
  - No period holds the day of asking itself, because the data of that day is not complete.
  - "last week" is the last full week, Monday to Sunday; "last month" and "last quarter" are full too.
  - A "so far" period without one complete day (this week, asked on a Monday) is left out.
  - No period is longer than query_metric accepts (limits.max_range_days), so there is no "this year".
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

# Not strftime("%B"): its names depend on the locale, and a request must be the same on every machine.
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")


@dataclass(frozen=True)
class Period:
    name: str
    meaning: str  # "" when the name says it all
    start: dt.date
    end: dt.date


def day(text: str) -> dt.date:
    """A date written YYYY-MM-DD. date.fromisoformat() alone also takes 20261221 and 2026-W52-1."""
    parsed = dt.date.fromisoformat(text)
    if parsed.isoformat() != text:
        raise ValueError(f"not a date as YYYY-MM-DD: {text!r}")
    return parsed


def _days(count: int) -> dt.timedelta:
    return dt.timedelta(days=count)


def _months_back(first: dt.date, count: int) -> dt.date:
    """The first day of the month `count` months before the one that starts on `first`."""
    for _ in range(count):
        first = (first - _days(1)).replace(day=1)
    return first


def compute(as_of: str) -> list[Period]:
    today = day(as_of)
    yesterday = today - _days(1)
    monday = today - _days(today.weekday())
    month = today.replace(day=1)
    quarter = month.replace(month=(month.month - 1) // 3 * 3 + 1)

    def named(first: dt.date) -> str:
        return f"{MONTHS[first.month - 1]} {first.year}"

    last_month, month_before = _months_back(month, 1), _months_back(month, 2)
    periods = [
        Period("yesterday", "", yesterday, yesterday),
        Period("last 7 days", "", today - _days(7), yesterday),
        Period("last week", "the last full week, Monday to Sunday", monday - _days(7), monday - _days(1)),
        Period("the week before last", "the full week before last week", monday - _days(14), monday - _days(8)),
        Period("this week so far", "", monday, yesterday),
        Period("last 30 days", "", today - _days(30), yesterday),
        Period("last month", f"the last full month, {named(last_month)}", last_month, month - _days(1)),
        Period("the month before last", f"the full month {named(month_before)}", month_before, last_month - _days(1)),
        Period("this month so far", named(month), month, yesterday),
        Period("last 90 days", "", today - _days(90), yesterday),
        Period("last quarter", "the last full calendar quarter", _months_back(quarter, 3), quarter - _days(1)),
    ]
    return [period for period in periods if period.start <= period.end]


def render(as_of: str) -> str:
    return "\n".join(
        f"- {period.name}{f' ({period.meaning})' if period.meaning else ''}: {period.start.isoformat()} to {period.end.isoformat()}"
        for period in compute(as_of)
    )
