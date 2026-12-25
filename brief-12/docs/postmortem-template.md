# Postmortem data-NNNN: <class> — <one line on what happened>

Copy this file to `postmortems/data-NNNN-<class>.md` for the most instructive run (PLAN.md, section 5).
Links are written for that folder. The sections are those of Brief 3 (`postmortems/TEMPLATE.md` in
`project43`), adapted to data drills.

Blameless: describe what the pipeline and the people saw and did. This repository is public: take times
and numbers from the files and tables below, and no account IDs, ARNs or bucket names.

Sources:

- **result**: `results/data-drills/<run>.json` (`bad_publish`: `results/data-drills/recovery/<run>.json`).
  Format: [`result.schema.json`](../drills/data/result.schema.json).
- **evidence**: `results/data-drills/evidence/<run>/`, named by `evidence` in the result: `run.json` and
  `history-<n>.json` (Step Functions history). It may be incomplete (`history` in `run.json`).
- **ops**: `rl_ops.ops_batches`, `ops_dq_results`, `ops_quarantine`, `ops_releases`. Queries are in the
  [runbook](../docs/runbooks/data-quarantine.md). `run.json` holds the runner's queries, not their rows.

A field that is null is written as "not applicable" or "not known", never filled in by hand.

- Class, variant, seed: `<>` (result `class`, `variant`, `seed`)
- Run: `<>` (result `run`; evidence: result `evidence`)
- Batch: `<>` (result `batch_id`, `source`, `dt`, `key`, `row_count`, `object_sha256`)
- Runbook followed: <link, or "none: nothing to repair">
- Date (UTC): <date of `run`>
- Author: <GitHub handle>

## Summary

<Three or four sentences: the injected fault, what caught it and how fast, what was published, how it ended.>

| What | Source |
|---|---|
| Injected fault | [`catalogue.yaml`](../drills/data/catalogue.yaml): `classes.<class>.injection`, `variants.<variant>` |
| Caught by, how fast | result `caught_at_stage`, `seconds_to_detection` |
| Outcome | result `final_status`, `bad_rows_published` |
| Why this run is the most instructive | the author |

## Hypothesis against result

| Question | Expected | This run | Held |
|---|---|---|---|
| Stage | result `expected_stage`; catalogue `caught_by` | result `caught_at_stage` | `stage_as_expected` |
| Label | `expected_label` | `label` (`label_source`) | `label_correct` |
| Culprit | catalogue `culprit_column` | `label_table`, `label_column` | `culprit_correct` |
| Seconds, landing to detection | `limit_seconds` | `seconds_to_detection` | `within_limit` |
| Rows inserted | catalogue `expected_rows_inserted`, if set | `rows_inserted`, `rows_existing` | |

Where no detection is expected, `within_limit` judges landing (`t_landed`) to `t_final`. For
`culprit_column` in angle brackets, the generator chose the column; `culprit_correct` is the verdict.

All runs of the class (the README results table, written by `tools/data_results_table.py`): <k of n,
median (min–max)>. Other runs of the class that differ, aborted ones included: <>

## Timeline (UTC, this run)

| Time | Event | Source |
|---|---|---|
| | batch sent | result `t_sent` |
| | object landed | result `t_landed`; ops `ops_batches.landed_at` |
| | execution started | result `t_execution_start`; evidence `history-<n>.json` |
| | lock taken | ops `ops_batches.lock_acquired_at` |
| | fault first reported | result `t_detected`; ops `recorded_at` of `ops_quarantine` or `ops_dq_results` (stage `publish`: of the final `ops_batches` row) |
| | merge finished | ops `ops_batches.published_at` |
| | lock released | ops `ops_batches.lock_released_at` |
| | run judged | result `t_final` |
| | runbook opened, first diagnosis step | owner's notes |
| | `late_data` only: marts corrected | result `t_marts_corrected`; ops `ops_releases.finished_at` |
| | `bad_publish` only: decision | result `t_decision` |
| | `bad_publish` only: batch removed | result `t_unpublished` |
| | `bad_publish` only: marts rebuilt | result `t_marts_rebuilt`; ops `ops_releases.finished_at` |
| | `bad_publish` only: corrected batch published | result `t_corrected_published` |

Drop the rows that do not apply and sort by time. `upstream_outage` sends no batch: `t_landed` is the
last landing of the source before the outage.

## Detection

<Did the right stage report it, for the right reason? Anything too early, too late or not at all?>

| What | Source |
|---|---|
| Checks and their numbers | result `checks[]`: `name`, `severity`, `failing_rows`, `metric`, `metric_value`, `limit`, `event_type`, `column_name`, `row_count` |
| The same in the tables | ops `ops_dq_results`: `check_name`, `metric_name`, `limit_value` |
| Refusal | ops `ops_quarantine.stage`, `failed_checks`; `ops_batches.status`, `stage`, `reason` |
| Too little history for the distribution check | result `insufficient_history` |
| False alarms in control runs | the false-alarm rows of the README results table, then the `control` result files they name |

## Diagnosis with the runbook

<Follow the runbook by hand, as if the cause were unknown. For each step: did it work as written, was
the output what the runbook said to expect, what was unclear or missing?>

Source: the owner's notes, the runbook's queries on the ops tables, and the label (ops `ops_batches.label`,
`label_table`, `label_column`; for a published batch only the result has a label).

## Mitigation and recovery

<What kept or removed the bad rows, and how long until the data was correct.>

| What | Source |
|---|---|
| Quarantined, nothing published | result `final_status`, `bad_rows_published`; ops `ops_quarantine.quarantine_key` |
| Table before and after | result `snapshot_before`, `snapshot_after` |
| `bad_publish`: rows removed | result `rows_deleted` |
| `bad_publish`: state before the bad batch | result `time_travel_count_before`; evidence `run.json` `time_travel` |
| `bad_publish`: decision to correct data | result `seconds_decision_to_correct_data`; marts: `t_marts_rebuilt` |
| `late_data`: marts corrected | result `seconds_to_mart_correction` |
| Stopped or incomplete run | result `abort_reason`; evidence `run.json` `abort_reason`, `problem` |

## What went well

-

## What went wrong or was surprising

-

## Not verified, and what the checks cannot see

-

## Action items

| Action | Type (runbook, check, limit, drill, tool, docs) | Pull request |
|---|---|---|
| | | |
