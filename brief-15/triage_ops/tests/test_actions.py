"""The table that joins what the agent proposes with what the owner may start."""

from __future__ import annotations

import json
import re

import pytest

from triage_ops import actions
from triage_ops.proposal import SCHEMA_PATH
from triage_ops.tests.builders import make

PROPERTIES = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))["properties"]
PROPOSED, DIAGNOSES = PROPERTIES["action"]["enum"], PROPERTIES["diagnosis"]["enum"]
PAIRS = [(proposed, diagnosis) for proposed in PROPOSED for diagnosis in DIAGNOSES]
ALLOWED = {("rebuild_marts", "backfill_marts", "late_data"), ("unpublish_batch", "escalate", "poisoned_record")}


def test_only_the_two_rows_of_the_table_may_start():
    for action in ("rebuild_marts", "unpublish_batch"):
        for proposed, diagnosis in PAIRS:
            expected = None if (action, proposed, diagnosis) in ALLOWED else "action_not_allowed_for_proposal"
            assert actions.refusal(action, make(action=proposed, diagnosis=diagnosis), []) == expected, (action, proposed, diagnosis)


def test_a_poisoned_batch_with_escalate_may_be_unpublished():
    assert actions.refusal("unpublish_batch", make(action="escalate", diagnosis="poisoned_record"), []) is None


def test_an_outage_with_escalate_may_not():
    """Its batch is the last good one."""
    assert actions.refusal("unpublish_batch", make(action="escalate", diagnosis="upstream_outage"), []) == "action_not_allowed_for_proposal"


@pytest.mark.parametrize(("action", "proposed", "diagnosis"), sorted(ALLOWED))
def test_nothing_starts_for_a_proposal_that_the_policy_replaced(action, proposed, diagnosis):
    assert actions.refusal(action, make(action=proposed, diagnosis=diagnosis), ["run_error:no_proposal"]) == "proposal_replaced_by_policy"


@pytest.mark.parametrize("action", ["release_batch", "backfill_marts", "escalate", "", "Rebuild_marts"])
def test_an_action_outside_the_table_never_starts(action):
    assert {actions.refusal(action, make(action=proposed, diagnosis=diagnosis), []) for proposed, diagnosis in PAIRS} == {"unknown_action"}


def test_the_table_is_the_one_of_the_interfaces():
    text = (SCHEMA_PATH.parents[1] / "docs" / "interfaces.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| `(\w+)` \| `(\w+)` \| `(\w+)` \| (\w+) \|$", text.split("## 9.")[1], re.MULTILINE)
    assert rows == [(name, *row.proposal_actions, *row.diagnoses, row.batch_status) for name, row in actions.ACTIONS.items()]


def test_most_proposals_start_nothing():
    found = {pair: names for pair in PAIRS if (names := actions.startable(make(action=pair[0], diagnosis=pair[1])))}
    assert found == {("backfill_marts", "late_data"): ["rebuild_marts"], ("escalate", "poisoned_record"): ["unpublish_batch"]}


def test_the_execution_name_fits_step_functions():
    for action in actions.ACTIONS:
        assert re.fullmatch(r"[A-Za-z0-9_-]{1,80}", actions.execution_name("20261223T100000Z-0123456789abcdef", action))
