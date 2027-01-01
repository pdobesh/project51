# Runbook: a batch was not published

Use this when a batch has the status `quarantined` or `error`, or when a batch you sent does not
appear in `rl_stg.stg_events`. The pipeline runs since 2026-12-31. Its drills
quarantined batches and removed published ones; nobody has followed this runbook step by step yet.

Run the queries as `rl-data-operator` in the workgroup `rl-data-ingest`. That role can read and can
send new batches. It cannot start an execution, delete anything or change a table, and none of the
steps below needs that.

## 1. Find the batch and its status

```sql
SELECT batch_id, source, dt, status, stage, reason, label, label_table, label_column,
       s3_key, execution_name, landed_at, recorded_at
FROM rl_ops.v_batch_status
WHERE recorded_at > current_timestamp - INTERVAL '1' DAY
  AND status <> 'published'
ORDER BY recorded_at DESC
```

| Status | Meaning | Go to |
|---|---|---|
| `quarantined` | the data was judged and refused | step 2 |
| `error` | something failed; the data was **not** judged | step 4 |
| `duplicate_object` | the same bytes were registered before; nothing to do | the earlier batch with the same `object_sha256` |
| `received`, `validated`, `audited` | still running, or the execution died | step 5 |
| no row at all | the object did not start an execution | step 6 |

## 2. Why was it refused?

`stage` says who refused it.

**`validate`**: the Lambda refused the file before any query ran. The reason is in the failures:

```sql
SELECT stage, failed_checks, quarantine_key
FROM rl_ops.ops_quarantine
WHERE batch_id = '<batch_id>'
```

**`audit`**: at least one check blocked it. Read the numbers:

```sql
SELECT check_name, event_type, column_name, severity, failing_rows, row_count,
       metric_name, metric_value, limit_value
FROM rl_ops.ops_dq_results
WHERE batch_id = '<batch_id>' AND severity IN ('block', 'warn')
ORDER BY severity, check_name
```

The label is a suggestion from fixed rules, not a finding. Confirm it with the numbers:

| Label | Look at | Usual cause |
|---|---|---|
| `schema_drift` | `missing_rows`, `retyped_rows`, or the validation failures | the producer renamed, removed or retyped a field |
| `null_explosion` | `null_rate` against its limit | the producer stopped filling a required field |
| `unit_change` | `robust_z` of one numeric field | seconds became milliseconds, or similar |
| `late_data` | `too_old_rows`, `future_rows` | an old file was sent again, or the producer's clock is wrong |
| `duplicate_batch` | `conflicting_ids` | an `event_id` was reused for different content |
| `unknown` | the validation failures | no rule fits: a size limit, a source that is not allowed |

## 3. Repair

Fix the producer first, then build the corrected batch and send it. It is a new batch: a new `batch_id`
in every event and in the key. A collector of Brief 11 gives a new one when `revision` is raised in its
`collectors/sources.yaml`, the drill generator with another seed. Do not overwrite the object under `incoming/` and do not delete the copy
under `quarantine/`: both are evidence.

If the check was wrong and the data is right, change `checks/limits.yaml` in a pull request with the
numbers from step 2 as the reason. Do not raise a limit only to let one batch pass. History that has to be
loaded late is the one exception: step 8.

Then check that the corrected batch is there:

```sql
SELECT status, row_count, rows_inserted, rows_existing
FROM rl_ops.v_batch_status
WHERE batch_id = '<new batch_id>'
```

`rows_inserted + rows_existing` must equal `row_count`.

## 4. Status `error`

Read `reason` and open the execution named in `execution_name` in the Step Functions console.

- **`lock_timeout`**: another execution held the lock for more than 15 minutes and was still running, or
  its status could not be read. Go to step 5 for that execution.
- **`CountMismatch`**: the merge ran, but the counts do not agree. Rows of this batch may be in
  `stg_events`. Stop, send nothing else for this source, and compare
  `SELECT count(*) FROM rl_stg.stg_events WHERE batch_id = '<batch_id>'` with `row_count`.
- **An Athena or Lambda error**: usually temporary.

Then send the same events again as a new batch, with a new `batch_id` as in step 3. A copy of the old
file under another key does not work: its events still name the old batch, and the validation refuses
them. Never overwrite the old object. Redrive in the Step Functions console does not help: the execution
ended in a `Fail` state, and a redrive only enters that state again.

If the error came after the merge, the rows are already in `stg_events` under the **old** `batch_id`. The
new batch then ends as `published` with `rows_inserted = 0`, and that is right: nothing is there twice.
Keep this in mind for step 7, where the old `batch_id` is the one to remove.

## 5. The status does not move

Open the execution named in `execution_name`.

- It is **running**: it waits for Athena or for the lock. Leave it.
- It **failed or timed out** without an `error` row: the lock may still be held. The lock item in the
  table `rl-data-locks` names its `holder` and `holder_arn`. Leave it there: the next batch looks the
  holder up, sees that it has ended and clears the lock by itself. Only when Step Functions cannot tell
  the holder's status does it wait until `expires_at`, one hour after the holder registered its batch.
- **Its Athena query is not stopped with it.** After an abort or a failure, open Athena, workgroup
  `rl-data-ingest`, recent queries. Stop a `MERGE` or `DELETE` that still runs, or wait for it to end,
  before you send the next batch.
- **Never redrive** an execution that ended while it held the lock. The redrive continues inside the
  locked section, but another execution may hold the lock by now, so two would write at once.

An execution that died without an `error` row still counts as on its way, and step 7 refuses its batch,
because nothing in the log tells a dead execution from a running one. Send the events again as a new
batch, as in step 3. They keep their `event_id`, so nothing is published twice.

## 6. There is no row for the object

- The key must be `incoming/source=<name>/dt=<date>/batch=<batch_id>/events.ndjson`.
- The source must be in `allowed_sources` in `checks/limits.yaml`, and the object must not be larger than
  `max_object_bytes`. Otherwise the rule does not match and nothing happens, without any record.
- The EventBridge rule must be enabled.
- If an execution exists but stopped in `RegisterFailed`, the object could not be read or its key
  could not be parsed. No row is written in that case; the execution's error is the only record.

## 7. A published batch was wrong

No check saw it, and the rows are public. This is the owner's decision, not a repair to try out.

1. Note the `batch_id`. The rows of a batch are those with its `batch_id` in `rl_stg.stg_events`.
2. Run the workflow `dbt-deploy.yml` with the job `unpublish`, the `batch_id` and a reason of one line, and
   approve it in the environment `data`. The reason is stored and printed, so no names and no account
   numbers in it. The job starts the state machine `rl-data-unpublish`, which takes the lock of the
   pipeline, deletes the rows of that batch, checks that none is left and writes the status `unpublished`.
   Then the job rebuilds the marts. A batch that Brief 15's approved action removed is gone from the marts only
   after the next `dbt build`. Batches of `synthetic_drills` are never in the marts.
3. Send the corrected batch. It needs corrected bytes: the bytes of a removed batch stay refused.

| The machine ends with | Meaning | What to do |
|---|---|---|
| `NotRemovable` | unknown batch, still on its way, already removed, or it inserted no rows of its own | nothing was changed; look at step 1 of this runbook |
| `UnpublishFailed` | it stopped on the way | open the execution. Then start the job again with the same input: it removes what is left, or only writes the missing row |

Check it:

```sql
SELECT status, reason, rows_deleted, snapshot_before, snapshot_after
FROM rl_ops.v_batch_status
WHERE batch_id = '<batch_id>'
```

`rows_deleted = 0` means that an earlier start had removed the rows and could not record it. The state
before the removal stays readable with `FOR VERSION AS OF <snapshot_before>` until the table is cleaned up.

## 8. Loading history older than 30 days

The check `timeliness` blocks events that are more than `max_age_seconds` (30 days) older than their landing.
That is right for a producer and wrong for a planned load of history. Such a load is the owner's decision and
goes through the pipeline like everything else, with the limit raised for its duration.

1. Choose the source and the days. Every `dt` must lie inside the range of the partition projection of
   `rl_raw.events`; a day outside it returns no rows and no error.
2. In a pull request, set `max_age_seconds` in `checks/limits.yaml` to the age of the oldest event plus a
   few days, and add the source to `allowed_sources` if it is not there. Write the source, the days and the
   end of the exception into the description. Merge it and apply the stack `12-ingest`: the limits are part of
   the Lambda package, and the source list is part of the EventBridge rule.
3. Run no drill and no other load until step 6. The raised limit holds for every source.
4. Send the batches one after another, the oldest day first. An object that is already under `incoming/`
   starts nothing and is never overwritten: raise the `revision` of the source, which gives new batch IDs
   and new keys. Events that are already published are not inserted again.
5. Check every batch as in step 3 of this runbook. Each one has the warning `late_data`: expected here.
6. Undo the pull request and apply again. Check that `max_age_seconds` is back.

Afterwards the last published batches of that source are the old ones, and the check `distribution` compares
the next batch with them. If it blocks, look at the numbers before you suspect the producer.
