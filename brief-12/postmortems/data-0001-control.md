# Postmortem data-0001: control — a good batch that only the new rule let through

Blameless. Times and numbers come from the result file and its evidence, except where another source is named. The drill passed. It is
the most instructive run because only a rule added minutes earlier kept a correct batch from being a false alarm, and because it shows
why 28 of 30 plain batches had been blocked before the drills.

- Class, variant, seed: `control`, 1 (few rows), 1798727860
- Run: `20261231T143755Z-control-1` ([result](../results/data-drills/20261231T143755Z-control-1.json)); evidence: `results/data-drills/evidence/20261231T143755Z-control-1/`
- Batch: `74c8a779d06d149b`, source `synthetic_drills`, dt 2026-12-31, 30 rows
- Runbook followed: none: nothing to repair
- Date (UTC): 2026-12-31
- Author: pdobesh

## Summary

A valid batch of 30 rows was published 35 seconds after landing, with no finding. The distribution check had recorded a robust
z-score above its limit of 3.5 for 4 of 10 numeric fields. No median was off by a factor of 10, so the rule that pull request 35 had
switched on for `synthetic_drills` (merged at 14:32 UTC, six minutes before this batch) let it pass. On z alone the check would have
blocked it. The price of the rule: smaller shifts of this source are no longer caught.

## Hypothesis against result

| Question | Expected | This run | Held |
|---|---|---|---|
| Stage | `accepted`, caught by nothing | `published`, caught at `none` | yes |
| Label | `nothing_wrong` | `nothing_wrong` (given by the drill runner) | yes |
| Culprit | none | none | yes |
| Seconds, landing to final status | at most 180 | 34.6 | yes |
| Rows inserted | not set in the catalogue | 30 inserted, 0 already present | |

All runs of the class: 11 of 11 accepted without a finding, landing to final status 34.5 seconds in the median (32.1–38.4). No run was
aborted. In 3 other runs (2, 3 and 6) a robust z-score was also above 3.5, so 4 of the 11 controls passed only through the tenfold rule.

## Timeline (UTC, this run)

| Time | Event | Source |
|---|---|---|
| 14:37:56.1 | batch sent | result `t_sent` |
| 14:37:59 | object landed | result `t_landed` |
| 14:38:00.4 | execution started | result `t_execution_start` |
| 14:38:06.8 | validation passed | evidence `history-1.json`, `Validate` |
| 14:38:09.1 to 14:38:18.3 | the five checks ran | evidence `history-1.json`, `Audit` |
| 14:38:20.9 | no blocking row found | evidence `history-1.json`, `HasNoBlock` |
| 14:38:23.4 | lock taken | evidence `history-1.json`, `AcquireLock` |
| 14:38:28.2 | merge finished | evidence `history-1.json`, `Merge` |
| 14:38:33.3 | lock released | evidence `history-1.json`, `ReleaseLock` |
| 14:38:33.6 | final status | result `t_final` |

## Detection

Nothing was detected, which is right: the batch is correct. The history held enough batches for the check to block
(`insufficient_history` is false). These are the fields above the limit of 3.5; all four have the severity `pass`:

| Event type | Field | Rows | Batch median | Robust z |
|---|---|---|---|---|
| `agent_run` | `model_latency_ms` | 5 | 3,831 | -52.3 |
| `drill_run` | `detection_seconds` | 15 | 92.2 | 15.7 |
| `drill_run` | `recovery_seconds` | 15 | 77.6 | 8.0 |
| `eval_result` | `gen_ai_usage_output_tokens` | 5 | 472 | 3.9 |

## Diagnosis

No runbook was followed; this explanation is from the check and its history. The z-score divides by the spread of the medians in the history. When the drills began, the history held five published batches with
near-equal medians ([PLAN.md](../PLAN.md), point 16), so the spread was very small and an ordinary difference gave a large score. The
medians of the history are not in the evidence of this run.
A real fault looks different: in the 5 `unit_change` runs the field multiplied by 1,000 had a score between about 17,700 and 46,000,
and 5 of 5 were blocked.

## Mitigation and recovery

None was needed in this run; no bad row was published. Before the drills, the owner opted `synthetic_drills` into the rule that
blocks only when the median also differs tenfold or more (pull request 35). The 28 blocked batches stay quarantined.

## What went well

- 0 of 11 controls were blocked after the change, and `unit_change`, a factor of 1,000, was still blocked in 5 of 5 runs.
- The check records its score also when it passes. Without that, this run would look unremarkable.

## What went wrong or was surprising

- Before the drills, the distribution check blocked 28 of 30 plain batches ([PLAN.md](../PLAN.md), point 16; there is no result file for
  them). A blocked batch never enters the history, so a narrow history can hardly widen by itself.
- The z-score alone was still wrong on good batches in the drills: 4 of 11 controls. The rule hides this, it does not repair it.
- The first batch on AWS took 12 minutes and held the lock for about 4 (`results/data-drills/skeleton/history-1.json`): with `startQueryExecution.sync`, Step Functions noticed the
  end of each query only about once a minute. Pull request 33 asks Athena every 2 seconds instead. In this run the lock was held for 10 seconds.

## Not verified, and what the checks cannot see

- A wrong value inside the allowed range passes every check. In the three `bad_publish` runs
  242 wrong rows were published that way, and the owner had to remove the batches.
- For `synthetic_drills`, a shift of a median by less than a factor of 10 passes the distribution check, however high its z-score. The
  drills tested only the factor 1,000.
- The planned history of 30 published batches was never reached before the drills; they started with 5.

## Action items

| Action | Type (runbook, check, limit, drill, tool, docs) | Pull request |
|---|---|---|
| Block `synthetic_drills` only from a tenfold change (done) | limit | 35 |
| Ask Athena every 2 seconds instead of `.sync` (done) | tool | 33 |
| Run `bad_publish` three times (done, 3 of 3 removed and corrected) | drill | none needed |
