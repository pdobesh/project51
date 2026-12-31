"""Every Athena query of the three machines runs as start, wait two seconds, ask for the state.

``startQueryExecution.sync`` is not used: Step Functions noticed the end of a query only about once a minute, so
a batch with queries of a second each took 12 minutes (measured 2026-12-31).
"""

from __future__ import annotations

import pytest

from test_statemachine_dataflow import INFRA, load

MACHINES = {"statemachine.asl.json": 15, "freshness.asl.json": 2, "unpublish.asl.json": 6}


def states(graph: dict):
    for name, state in graph.items():
        yield name, state
        for branch in state.get("Branches", []):
            yield from states(branch["States"])
        if "ItemProcessor" in state:
            yield from states(state["ItemProcessor"]["States"])


def test_every_machine_is_covered():
    assert {path.name for path in INFRA.glob("*.asl.json")} == set(MACHINES)


@pytest.mark.parametrize("file", MACHINES)
def test_a_query_is_started_and_then_asked_every_two_seconds(file):
    every = dict(states(load(INFRA / file)["States"]))
    assert not [n for n, s in every.items() if str(s.get("Resource", "")).endswith(".sync")]
    started = [n for n, s in every.items() if str(s.get("Resource", "")).endswith(":athena:startQueryExecution")]
    assert len(started) == MACHINES[file]
    for start in started:
        name = start.removesuffix("Start")
        outer, = [s for n, s in every.items() if n == name]
        inner = outer["Branches"][0]["States"]
        assert outer["Branches"][0]["StartAt"] == start and inner[start]["Next"] == f"{name}Wait"
        assert inner[f"{name}Wait"] == {"Type": "Wait", "Comment": "athena poll", "Seconds": 2, "Next": f"{name}Poll"}
        assert inner[f"{name}Poll"]["Resource"].endswith(":athena:getQueryExecution")
        ended = inner[f"{name}Ended"]
        assert {c["StringEquals"]: c["Next"] for c in ended["Choices"]} == {
            "SUCCEEDED": f"{name}Done", "QUEUED": f"{name}Wait", "RUNNING": f"{name}Wait"}
        assert ended["Default"] == f"{name}Failed" and inner[f"{name}Failed"]["Error"] == "Athena.QueryFailed"
        # The retry of the query as a whole sits outside, so a failed statement is submitted again.
        assert all("Athena.QueryFailed" in rule["ErrorEquals"] for rule in outer["Retry"])
