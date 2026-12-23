"""The IAM check of the golden files with a small local evaluator instead of AWS.

The evaluator knows only what these policies use. It shows that the cases and the policies agree; that IAM
agrees too is what tools/check_golden.py asks AWS.
"""

from __future__ import annotations

import json
import re

import pytest

from bootstrap import rules
from tools import check_golden


def matches(pattern: str, value: str) -> bool:
    pattern = re.escape(pattern).replace(r"\$\{\*\}", re.escape("*")).replace(r"\*", ".*").replace(r"\?", ".")
    return re.fullmatch(pattern, value, re.IGNORECASE | re.DOTALL) is not None


def condition_holds(condition: dict, context: dict) -> bool:
    for operator, keys in condition.items():
        for key, wanted in keys.items():
            if operator.startswith("ForAllValues"):
                raise NotImplementedError(operator)
            exact = operator == "StringEquals"
            if key not in context or not any(w == context[key] if exact else matches(w, context[key]) for w in rules.as_list(wanted)):
                return False
    return True


def decide(policies: list[dict], action: str, resource: str, context: dict) -> str:
    result = "implicitDeny"
    for s in (s for policy in policies for s in policy["Statement"]):
        if "NotAction" in s:
            hit = not any(matches(a, action) for a in rules.as_list(s["NotAction"]))
        else:
            hit = any(matches(a, action) for a in rules.as_list(s["Action"]))
        if hit and "NotResource" in s:
            hit = not any(matches(r, resource) for r in rules.as_list(s["NotResource"]))
        elif hit:
            hit = any(matches(r, resource) for r in rules.as_list(s["Resource"]))
        if hit and condition_holds(s.get("Condition", {}), context):
            if s["Effect"] == "Deny":
                return "explicitDeny"
            result = "allowed"
    return result


class Iam:
    def simulate_custom_policy(self, PolicyInputList, ActionNames, ResourceArns, ContextEntries):  # noqa: N803
        context = {entry["ContextKeyName"]: entry["ContextKeyValues"][0] for entry in ContextEntries}
        decision = decide([json.loads(p) for p in PolicyInputList], ActionNames[0], ResourceArns[0], context)
        return {"EvaluationResults": [{"EvalDecision": decision}]}


class Analyzer:
    def __init__(self, findings=()):
        self.findings, self.calls = list(findings), []

    def get_paginator(self, name):
        assert name == "validate_policy"
        return self

    def paginate(self, **request):
        self.calls.append(request)
        return [{"findings": self.findings}]


def test_every_case_is_as_expected(capsys):
    assert check_golden.simulate(Iam(), *rules.load()) == 0, capsys.readouterr().out


def test_pass_cases_cover_every_role():
    roles, _ = rules.load()
    assert {case[2].rsplit("/", 1)[-1] for case in check_golden.pass_cases(roles)} == set(roles)


def test_a_lost_guard_is_found():
    roles, managed = rules.load()
    policy = roles["rl-data-ci-apply"]["inline_policies"]["rl-data-ci-apply"]
    policy["Statement"] = [s for s in policy["Statement"] if s["Sid"] != "DenyPassingAnyOtherRole"]
    assert check_golden.simulate(Iam(), roles, managed) > 0


def test_every_policy_is_validated_and_a_warning_counts():
    roles, managed = rules.load()
    analyzer = Analyzer()
    assert check_golden.validate(analyzer, roles, managed) == 0
    assert len(analyzer.calls) == 2 * len(roles) + len(managed)
    finding = {"findingType": "WARNING", "issueCode": "X", "findingDetails": "d"}
    assert check_golden.validate(Analyzer([finding]), roles, managed) == len(analyzer.calls)


def test_the_profile_is_required():
    with pytest.raises(SystemExit):
        check_golden.main([])
