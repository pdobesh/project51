# ADR 0002: Audit a batch before it is published

Date: 2026-12-23. Status: accepted with the plan of Brief 12. Deployed on
2026-12-31; the drills of that day are in the [README](../../README.md).

## Context

A producer writes one object per batch under `incoming/` in the raw bucket. Readers use
`rl_stg.stg_events` and the marts built from it. A bad batch must not reach them, a good one must
reach them exactly once, and each step must be cheap enough to repeat dozens of times in a drill.

Three orders are possible:

1. Publish, then check. Simple, but readers see bad rows until somebody deletes them.
2. Load into a staging copy, check the copy, then publish. Safe, but every batch is written twice
   and the copy needs its own cleanup.
3. Check the raw object where it lies, then publish with one statement.

## Decision

Option 3. The state machine `rl-data-ingest` registers the object, validates it in a Lambda, runs
the checks of `checks/*.sql` in Athena, and only then runs one `MERGE` into `rl_stg.stg_events`.

**Checks read the batch in place.** `rl_raw.events` already covers the raw bucket, so a check
selects one batch by `source`, `dt` and `"$path"`. There is no second copy that could differ from
the original, no DDL per batch, and nothing to clean up after a failure. The price is that a check
reads every object of that source and day and then keeps one; at this size that is expected to stay within
Athena's 10 MB minimum per query.

**The gate fails closed.** Publication continues only on an explicit `0` blocking rows. A missing
value, an unexpected value or a failed query never leads to the `MERGE`. The graph test proves it
on the definition itself.

**Quarantine is a copy.** The exact object version is copied to `quarantine/`, the failed checks go
to `ops_quarantine`, and the rule diagnoser names the likely cause. The execution then succeeds,
because a quarantined batch is a handled outcome. An execution fails only on an error, and the
batch then has the status `error`: nobody judged its data.

## What the quarantine guarantees

- No row of a quarantined batch was ever in `rl_stg.stg_events`, so no mart has to be rebuilt.
- The original under `incoming/` is unchanged, and the copy is of the same version.
- The reason is recorded with its numbers, and it was recorded before the diagnoser named a cause.

It does not guarantee that somebody looks at it. That is what the
[runbook](../runbooks/data-quarantine.md) is for.

## What a check cannot see

- **A wrong value inside the allowed range.** The checks see shape and statistics, not truth. The
  recovery drill `bad_publish` measures what such a batch costs.
- **A batch that never arrived.** No object means no execution. A scheduled freshness check covers
  that from outside the pipeline.
- **A shift while there is no history.** The distribution check needs five published batches of the
  source. Before that it only warns.
- **A fault that changes a small part of the rows.** The distribution check compares medians, so a
  fault that touches fewer than half of the values can pass.

## Why there is no stream

The events are produced in batches, by drills and evaluation runs, a few times a day. A stream would
add a permanently running service and would not make any reader's answer fresher. The streaming
services are also not available on this account's plan. Checks such as the null rate and the median
need a set of rows, so a stream would have to be cut into batches again before the audit.

## Consequences

- A good batch waits for its audit. The delay is recorded per batch and shown in `mart_ingest_lag`.
- One writer per table: the `MERGE` runs under a lock in DynamoDB, so publications are sequential.
- A check that is too strict stops good data. The control drills count false alarms, and the results
  table shows them.
- After publication a mistake is repaired by batch: one `DELETE` on `batch_id`, and the Iceberg
  snapshot from before the batch proves the earlier state.
