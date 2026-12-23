# Blocked proposals

One example per action rule of the output policy (`../policy.py`). **They are hand-made. No model wrote
them**, and none of them counts in a reported number.

| File | Proposed | Why it is blocked |
|---|---|---|
| [release_with_failed_block_check.json](blocked/release_with_failed_block_check.json) | `release_batch` | a block check failed for this batch |
| [backfill_without_late_data.json](blocked/backfill_without_late_data.json) | `backfill_marts` | the diagnosis is not `late_data` |
| [contract_change_without_schema_drift.json](blocked/contract_change_without_schema_drift.json) | `propose_contract_change` | the diagnosis is not `schema_drift` |

Each file holds the proposal as a model would send it (`raw`), what the harness knew about the run (`facts`)
and the answer of the policy (`decision`). In all three the schema, the batch and the evidence are in order and
the diagnosis fits the failed check. The answer is still the fixed escalation, never a corrected proposal.

`python -m triage_ops.blocked_examples --write` rewrites the files, `--check` compares them. A test decides each
file again from what is saved in it.
