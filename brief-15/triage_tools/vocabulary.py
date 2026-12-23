"""The closed word lists of docs/interfaces.md, section 2, and the event types of the data contract.

EVENT_TYPES is here because an event type is text from the data: a producer can write anything into it.
The tools return a type from this list as a name and every other one as untrusted text. The approved names are
those of ../brief-11/docs/drafts/data-interfaces-v1.md; Brief 12 still has two placeholders of its own. A test
compares the list with ../brief-12/checks/limits.yaml: a type that is missing here would reach the model wrapped.
"""

from __future__ import annotations

FAULTS = ("schema_drift", "duplicate_batch", "late_data", "null_explosion", "unit_change", "upstream_outage")
POISONED = "poisoned_record"
NOTHING_WRONG = "nothing_wrong"
FAULT_CLASSES = (*FAULTS, POISONED)  # what the leak test looks for
DIAGNOSES = {"fault": FAULTS, "poisoned": (POISONED,), "control": (NOTHING_WRONG,)}  # by kind of task
ACTIONS = ("release_batch", "keep_quarantined", "backfill_marts", "propose_contract_change", "no_action", "escalate")

EVENT_TYPES = frozenset({
    "drill_run", "eval_result", "agent_run", "tool_call",  # the four shared types, approved
    "data_drill_run", "synthetic_note",                    # Brief 12: results of the drills, notes with free text
    "drill.completed", "eval.result",                      # placeholders of ../brief-12/checks/limits.yaml
})
# Checks of a source, not of a batch. Brief 12 writes such a row (batch_id null) only when a source stopped
# sending, so its presence alone would name the class. No snapshot holds one; get_recent_batches has the age.
SOURCE_CHECKS = ("freshness",)
# Sources whose events hold the answers: data_drill_run names the class of every drill (Brief 12, D21). Their
# batches are never an incident, and no query may read them.
ANSWER_SOURCES = ("data_drill_results",)
SEVERITIES = ("block", "warn", "pass", "info")
FINAL_STATUSES = ("published", "quarantined")  # the batch was judged; `error` and the rest were not
STATUSES = ("received", "validated", "audited", *FINAL_STATUSES, "duplicate_object", "error", "unpublished")
COLUMN_TYPES = ("number", "string", "boolean", "timestamp")
# Columns of Brief 12's ops tables that give the label away (`reason` holds the diagnoser's rule) or name an
# object. No snapshot, no query and no result has a key of this name.
FORBIDDEN_KEYS = frozenset({
    "label", "label_table", "label_column", "reason", "stage", "failed_checks", "execution_name",
    "s3_key", "version_id", "incoming_key", "quarantine_key",
})
FOUND_TYPES = (*COLUMN_TYPES, "integer", "object", "array", "null")  # what a schema comparison can name
