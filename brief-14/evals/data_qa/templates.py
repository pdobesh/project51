"""Arm T: a question becomes one metric request by rules, or it does not match (Brief 14, PLAN.md B3). No model.

    Matcher(model).match("How many drills were detected within the limit last week?", "2026-12-21")
    -> {"metric": "drills_detected_within_limit", "dimensions": [], "filters": {}, "start": "2026-12-14",
        "end": "2026-12-20", "limit": 50}

The one rule: a question matches when exactly one request explains every word of it. A word is explained by

    the metric    a synonym of the semantic file, the metric's own name, or its phrase in templates.yaml
    a period      exactly one: a period of agent/periods.py, "last 14 days", a month, a day, "from 3 to 9 May 2026"
    a grouping    "per drill", "each week", "day by day"
    a filter      an allowed value, "configuration B"
    nothing       a filler, or a word that repeats what a row of the metric's dataset is

A question starts with an opener ("how many"). Only a period or a grouping may stand before it.

The words are in templates.yaml. A word nobody explains ("average", "not", "why", "delete") asks for something
the request would not express, so the question does not match; so does a question that two metrics explain. That
is precision before coverage: a question without a match costs a refusal, a wrong match costs a wrong number.

Only public metrics are candidates: the arm runs as rl-data-agent. Every candidate passes semantic.compile.check,
so a grouping or a filter the metric does not allow is no match either.

What the arm cannot see: that a question it can read means something else to a person, and that the period asked
about lies outside the data (a count is then 0). The scoreboard counts both.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Iterator
from pathlib import Path

import yaml

from agent import periods
from semantic.compile import Rejected
from semantic.compile import check as check_request
from semantic.model import Metric, Model

PATH = Path(__file__).with_name("templates.yaml")
KEYS = {"version", "openers", "fillers", "unclear", "restates", "metrics", "group_words", "dimensions", "filters", "periods"}
EDGE = "?!.,;:\"()"
LAST_DAYS = ("last", "past", "previous")
MONTH_NUMBER = {name.lower(): number for number, name in enumerate(periods.MONTHS, start=1)}
DAY_NUMBER = re.compile(r"([1-9]|[12]\d|3[01])(?:st|nd|rd|th)?")
YEAR = re.compile(r"20\d\d")
VALUE = "{value}"

Phrase = tuple[str, ...]
Part = tuple  # ("metric",) | ("period", start, end) | ("group", dimension) | ("filter", dimension, value)


class TemplateError(ValueError):
    """templates.yaml does not fit the semantic file or its own shape."""


def words(text: str) -> Phrase:
    return tuple(word for word in (raw.strip(EDGE) for raw in text.lower().split()) if word)


class Matcher:
    def __init__(self, model: Model, path: Path = PATH):
        self._model = model
        spec = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(spec, dict) or set(spec) != KEYS or spec["version"] != 1:
            raise TemplateError(f"{path.name}: the keys must be exactly {sorted(KEYS)}, version 1")
        # A new dimension or dataset must be named here too, if only with an empty list: a forgotten one would
        # look like a question the arm cannot answer.
        for key, expected in (("restates", model.datasets), ("dimensions", model.dimensions),
                              ("filters", [d.name for d in model.dimensions.values() if not d.is_time_grain])):
            if set(spec[key]) != set(expected):
                raise TemplateError(f"{path.name}: {key} must name exactly {sorted(expected)}")
        unknown = set(spec["metrics"]) - set(model.metric_names("public"))
        if unknown:
            raise TemplateError(f"{path.name}: metrics names {sorted(unknown)}, which are no public metrics")
        self._openers = _phrases(spec["openers"])
        self._unclear = _phrases(spec["unclear"])
        self._periods = {phrase: name for name, texts in spec["periods"].items() for phrase in _phrases(texts)}
        fillers = _phrases(spec["fillers"])
        self._vocabulary = {
            name: self._words_of(model.metrics[name], spec, fillers) for name in model.metric_names("public")
        }

    def match(self, question: str, as_of: str) -> dict | None:
        """The one request that explains every word of the question, or None."""
        asked, today = words(question), periods.day(as_of)
        if any(asked[at:at + len(phrase)] == phrase for phrase in self._unclear for at in range(len(asked))):
            return None
        named = {period.name: (period.start, period.end) for period in periods.compute(as_of)}
        requests = {}
        for name in self._vocabulary:
            for parts in self._readings(name, asked, today, named):
                request = self._request(name, parts)
                if request is not None:
                    requests[json.dumps(request, sort_keys=True)] = request
        return next(iter(requests.values())) if len(requests) == 1 else None

    # --- the words of one metric ------------------------------------------------------------------

    def _words_of(self, metric: Metric, spec: dict, fillers: list[Phrase]) -> dict[Phrase, list[Part | None]]:
        """Every phrase that explains something in a question about this metric. None: it asks for nothing."""
        out: dict[Phrase, list[Part | None]] = {}

        def add(phrase: Phrase, part: Part | None) -> None:
            if part not in out.setdefault(phrase, []):
                out[phrase].append(part)

        for phrase in [*fillers, *_phrases(spec["restates"][metric.dataset])]:
            add(phrase, None)
        for text in (*metric.synonyms, metric.name):
            add(words(text), ("metric",))
        for phrase in _phrases(spec["metrics"].get(metric.name, [])):
            add(phrase, ("metric",))
        groups = [words(text) for text in spec["group_words"]]
        for dimension in metric.dimensions:
            for name in _phrases(spec["dimensions"][dimension]):
                for group in groups:
                    add((*group, *name), ("group", dimension))
                    # "per configuration and suite": "and" is explained only here, between two groupings.
                    add((*group, *name, "and"), ("group", dimension, "and"))
                add(name, ("and", dimension))
                add((*name, "by", *name), ("group", dimension))
        for dimension in metric.filters:
            values = self._model.dimensions[dimension].values
            patterns = spec["filters"][dimension]
            if values is None:
                pairs = [(text, value) for value, texts in patterns.items() for text in texts]
            else:
                pairs = [(pattern.replace(VALUE, value), value) for pattern in patterns for value in values]
            for text, value in pairs:
                add(words(text), ("filter", dimension, value))
        return out

    # --- reading a question -----------------------------------------------------------------------

    def _readings(self, metric: str, asked: Phrase, today: dt.date, named: dict) -> Iterator[frozenset[Part]]:
        """Every way to explain the whole question with this metric's words, as the parts it names."""
        vocabulary = self._vocabulary[metric]
        longest = max(map(len, vocabulary))
        todo = [(0, frozenset(), False, False)]
        seen = set()
        while todo:
            state = todo.pop()
            if state in seen:
                continue
            seen.add(state)
            at, parts, open_and, opened = state
            if at == len(asked):
                if opened and not open_and:
                    yield parts
                continue
            if not opened and not open_and:
                todo += [(at + len(opener), parts, False, True) for opener in self._openers if asked[at:at + len(opener)] == opener]
            spans = [(size, part) for size in range(1, min(longest, len(asked) - at) + 1) for part in vocabulary.get(asked[at:at + size], ())]
            spans += [(size, ("period", start, end)) for size, start, end in self._periods_at(asked, at, today, named)]
            for size, part in spans:
                joins = part is not None and part[0] == "and"
                if joins != open_and:  # the second name of "per X and Y" stands right after the "and", and only there
                    continue
                if not opened and part is not None and part[0] not in ("period", "group", "and"):
                    continue
                kind = None if part is None else ("group", part[1]) if part[0] in ("group", "and") else part
                if kind is not None and kind != ("metric",) and any(_same_slot(kind, other) for other in parts):
                    continue
                todo.append((at + size, parts if kind is None else parts | {kind}, part is not None and part[-1] == "and", opened))

    def _periods_at(self, asked: Phrase, at: int, today: dt.date, named: dict) -> Iterator[tuple[int, dt.date, dt.date]]:
        """(number of words, first day, last day) of each period that starts at this word. Like agent/periods.py,
        no period reaches the day of asking: its data is not complete."""
        yesterday = today - dt.timedelta(days=1)
        for phrase, name in self._periods.items():
            if asked[at:at + len(phrase)] == phrase and name in named:
                yield len(phrase), *named[name]
        rest = asked[at:]
        if len(rest) >= 3 and rest[0] in LAST_DAYS and rest[1].isdecimal() and rest[2] == "days" and 0 < int(rest[1]) <= 366:
            yield 3, today - dt.timedelta(days=int(rest[1])), yesterday
        for size, start, end in _dates(rest, today):
            if start <= yesterday:
                yield size, start, min(end, yesterday) if start != end else end

    def _request(self, metric: str, parts: frozenset[Part]) -> dict | None:
        found = [part for part in parts if part[0] == "period"]
        if ("metric",) not in parts or len(found) != 1:
            return None
        grouped = {part[1] for part in parts if part[0] == "group"}
        request = {
            "metric": metric,
            "dimensions": [name for name in self._model.metrics[metric].dimensions if name in grouped],
            "filters": {part[1]: [part[2]] for part in sorted(part for part in parts if part[0] == "filter")},
            "start": found[0][1].isoformat(), "end": found[0][2].isoformat(), "limit": self._model.limits.max_rows,
        }
        try:
            check_request(self._model, request)
        except Rejected:
            return None
        return request


def _phrases(texts: list) -> list[Phrase]:
    if not isinstance(texts, list) or not all(isinstance(text, str) and words(text) for text in texts):
        raise TemplateError(f"expected a list of phrases, found {texts!r} (YAML reads a bare on, off, yes or no as a boolean: quote it)")
    return [words(text) for text in texts]


def _same_slot(one: Part, other: Part) -> bool:
    """One period, and one value or grouping per dimension: "oom-kill and disk-full" is two questions."""
    return one[0] == other[0] and (one[0] == "period" or one[1] == other[1])


def _iso(word: str) -> dt.date | None:
    try:
        return periods.day(word)
    except ValueError:
        return None


def _date(year: int, month: int, day: int) -> dt.date | None:
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def _dates(rest: Phrase, today: dt.date) -> Iterator[tuple[int, dt.date, dt.date]]:
    """Calendar days and months at the start of `rest`. Without a year: the last one that has begun."""
    first = _iso(rest[0])
    if first is not None:
        yield 1, first, first
    if len(rest) >= 4 and (rest[0], rest[2]) in (("from", "to"), ("between", "and")):
        first, last = _iso(rest[1]), _iso(rest[3])
        if first is not None and last is not None and first < last < today:  # an end the data has not reached is no match
            yield 4, first, last
    for size, first, last in _spans(rest, today):
        if first < last < today:
            yield size, first, last
    # A month needs a preposition: "may" and "march" are also verbs.
    if len(rest) >= 2 and rest[0] in ("in", "during", "for") and rest[1] in MONTH_NUMBER:
        number = MONTH_NUMBER[rest[1]]
        yield 2, *_month(today.year if number <= today.month else today.year - 1, number)
        if len(rest) >= 3 and YEAR.fullmatch(rest[2]):
            yield 3, *_month(int(rest[2]), number)
    if len(rest) >= 2:
        for day, month in ((rest[0], rest[1]), (rest[1], rest[0])):
            if month in MONTH_NUMBER and (found := DAY_NUMBER.fullmatch(day)):
                number, of_month = MONTH_NUMBER[month], int(found.group(1))
                this_year = _date(today.year, number, of_month)
                recent = _date(today.year - 1, number, of_month) if this_year and this_year > today else this_year
                if recent is not None:
                    yield 2, recent, recent
                if len(rest) >= 3 and YEAR.fullmatch(rest[2]) and (exact := _date(int(rest[2]), number, of_month)):
                    yield 3, exact, exact


def _spans(rest: Phrase, today: dt.date) -> Iterator[tuple[int, dt.date, dt.date]]:
    """Days of one month: "from 3 to 9 May 2026", "between 3 and 9 May", "3 to 9 May", and "on 3 and 4 May" for two
    days that follow each other. Two days with a gap between them are not one period."""
    pair = (rest[0], rest[2]) if len(rest) >= 5 else None
    lead = 1 if pair in (("from", "to"), ("between", "and"), ("on", "and")) else 0
    if len(rest) < lead + 4 or (lead == 0 and rest[1] != "to") or rest[lead + 3] not in MONTH_NUMBER:
        return
    days = [DAY_NUMBER.fullmatch(rest[lead]), DAY_NUMBER.fullmatch(rest[lead + 2])]
    if not all(days):
        return
    first, last = (int(day.group(1)) for day in days)
    if rest[0] == "on" and last != first + 1:
        return
    number = MONTH_NUMBER[rest[lead + 3]]
    exact = len(rest) >= lead + 5 and YEAR.fullmatch(rest[lead + 4])
    year = int(rest[lead + 4]) if exact else today.year
    if not exact and (end := _date(year, number, last)) and end >= today:
        year -= 1
    start, end = _date(year, number, first), _date(year, number, last)
    if start and end:
        yield lead + 4 + bool(exact), start, end


def _month(year: int, number: int) -> tuple[dt.date, dt.date]:
    following = dt.date(year + number // 12, number % 12 + 1, 1)
    return dt.date(year, number, 1), following - dt.timedelta(days=1)
