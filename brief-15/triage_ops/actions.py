"""The actions the owner may start, and for which proposal (docs/interfaces.md, section 9). The one table.

    refusal(action, proposal, violations) -> str | None    None when the action may start, otherwise a code

The words are not the ones of the proposal: the agent proposes one of six actions, the owner starts one of these. A
proposal never starts anything by itself, and an action that is not in the table cannot be started at all.

`release_batch` is left out on purpose: a batch gets into quarantine only through a failed validation or a failed block
check, and the output policy forbids the release in both cases, so there is no proposal it could belong to.

The proposal has to be the model's own. When the output policy replaced it, `violations` is not empty and the action is the
policy's fixed `escalate`: without this rule a failed run on a healthy published batch would allow `unpublish_batch`. The
diagnosis counts for the same reason: an outage ends in `escalate` too, and its batch is the last good one.

`batch_status` is what the state machine has to find when it reads the batch again. Nothing here checks it: between this
check and the action the status can change, so only the check right before the action counts.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Action:
    proposal_actions: frozenset[str]  # the action of the proposal has to be one of these
    diagnoses: frozenset[str]  # and its diagnosis one of these
    batch_status: str


# The second row is a proposal of this brief and waits for the owner's decision.
ACTIONS = {
    "rebuild_marts": Action(frozenset({"backfill_marts"}), frozenset({"late_data"}), "published"),
    "unpublish_batch": Action(frozenset({"escalate"}), frozenset({"poisoned_record"}), "published"),
}

UNKNOWN_ACTION = "unknown_action"
REPLACED = "proposal_replaced_by_policy"
NOT_ALLOWED = "action_not_allowed_for_proposal"


def refusal(action: str, proposal: dict, violations: list[str]) -> str | None:
    """Why the action may not start for this valid proposal, as a code."""
    if action not in ACTIONS:
        return UNKNOWN_ACTION
    if violations:
        return REPLACED
    row = ACTIONS[action]
    if proposal["action"] not in row.proposal_actions or proposal["diagnosis"] not in row.diagnoses:
        return NOT_ALLOWED
    return None


def startable(proposal: dict) -> list[str]:
    """The actions the owner may start for this valid proposal of the model. Often none."""
    return [action for action in ACTIONS if refusal(action, proposal, []) is None]


def execution_name(proposal_id: str, action: str) -> str:
    """The same for every attempt: Step Functions refuses a second execution with the name of an earlier one."""
    return f"{proposal_id}-{action}"
