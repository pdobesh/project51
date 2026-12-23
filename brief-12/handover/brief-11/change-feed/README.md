# Change feed of `dim_drill`: change data capture, micro-batch

SHOULD item of Brief 12, prepared offline. One dimension arrives as inserts, updates and deletes with a
sequence number. Each dbt run applies the changes that have arrived, in order, and a dbt snapshot keeps
the history.

**It is a micro-batch, not a stream.** Nothing happens between two runs. The delay is the time to the next
`dbt build`. There is no Kinesis, DMS or log reader, and **no producer exists**: the feed in `fixtures/` is
synthetic (`synthetic = true`), written by `brief-12/tools/build_change_feed.py`, with made-up limits.

## Why `dim_drill`

One row per platform drill: its repository, from where detection and recovery are measured, and the two
limits. It is small (seven drills are known today), it changes for a real reason (a limit is tuned, a drill
is added or retired), and its history answers a real question: which limit was in force when a run was
made. Brief 11 plans `dim_task` and `dim_config`, so the name is free. The key is the name of the drill,
which is unique across the repositories of Briefs 3 and 4 today.

`fct_drill_runs` does not need it: every `drill_run` event carries the limits of its own run.

## Files

| Here | Destination in `brief-11/` | What it is |
|---|---|---|
| `dbt/models/sources/change_feed.yml` | `dbt/models/sources/` | the source, with the fixture for DuckDB |
| `dbt/models/staging/stg_dim_drill_changes.sql` | `dbt/models/staging/` | ephemeral: types, validity, one row per different content |
| `dbt/models/staging/stg_dim_drill_change_log.sql` | same | incremental `merge`: the applied changes 1 to n, without a hole |
| `dbt/models/staging/stg_dim_drill_latest.sql` | same | ephemeral: last change per drill, deleted ones included |
| `dbt/models/core/dim_drill.sql`, `.yml` | `dbt/models/core/` | the current state |
| `dbt/snapshots/snap_dim_drill.yml` | `dbt/snapshots/` | the dbt snapshot |
| `dbt/models/core/dim_drill_history.sql` | `dbt/models/core/` | the snapshot without the markers of deleted drills |
| `dbt/models/core/dim_drill_feed_problems.sql` | `dbt/models/core/` | what is wrong with the feed; empty when all is well |
| `dbt/tests/*.sql` | `dbt/tests/` | an error in the feed fails the run, a warning warns |
| `dbt/macros/` | `dbt/macros/` | the column list and `xdb_utc_timestamp` |
| `fixtures/change_feed/` | `fixtures/change_feed/` | six batches with 13 changes |

## The feed

One object per batch: `change-feed/dim_drill_changes/batch=<batch_id>/changes.ndjson`. One line is one
change:

```json
{"batch_id":"<16 hex>","change_seq":4,"changed_at":"2026-12-03T10:15:00.000Z","detection_from":"injected","detection_limit_seconds":300,"drill":"disk-full","op":"update","recovery_from":"mitigated","recovery_limit_seconds":600,"source_repo":"example/drills","synthetic":true}
```

- `change_seq` is one sequence for the whole feed, from 1, without holes. It fixes the order. The time
  does not.
- An `insert` and an `update` carry the whole row, a `delete` only the key.
- `changed_at` is later than the previous change of the same drill. The history needs it: two versions of a
  drill with one time would get the same `dbt_scd_id`.

## How each case is settled

| Case | What happens |
|---|---|
| Changes out of order | Applied by `change_seq`, inside a batch and across batches |
| The same change twice | One change |
| The same batch twice, under any ID | Nothing changes |
| Several changes of one drill in one batch | All are in the log; the last one is the state |
| Delete, then a new insert | The drill exists again |
| Update or delete of an unknown drill, insert of an existing one | Applied (an update carries the whole row) and reported as `warn`. A late insert never looks like this: its missing number holds the feed first |
| **Gap** | **The feed is held before it.** The changes before the gap are applied, the later ones wait. `dim_drill_feed_problems` names the missing range and the run is red until it arrives |
| Two contents for one number | Held, `conflicting_content`. If the number was applied already, the first content stays and the conflict is only reported |
| Invalid record, time not later | Held, `invalid_record` or `time_not_later` |

Because the feed is held, `dim_drill` always shows a state that the source really had, although perhaps an
old one. No model reads `dim_drill_feed_problems`, so its failing test turns the run red but does not stop
the dimension or the snapshot.

**A lost last batch cannot be seen.** A gap shows only when a higher number arrives. To close this, the
producer would have to send its highest number regularly.

### Repair

- Gap: send the missing change in a new batch.
- Conflict, invalid record: add the wrong batch to the variable `change_feed_ignored_batches` (a list, so it
  is a reviewed change in Git) and send all its good changes again in a new batch. An object is never
  changed.
- A wrong change that was applied: the source sends a new update. The log is not edited.
- The log has `full_refresh: false`: `--full-refresh` leaves it alone. After a conflict, a rebuild could
  stop earlier than the log already is.

## What the snapshot cannot show

A dbt snapshot compares the state at one run with the state at the run before. **It sees no state between
two runs.** It does not only leave such a version out, it also makes the one before look longer:

| In the fixtures | The snapshot says | True |
|---|---|---|
| `oom-kill` changed at 6 and at 8, between two runs | version 3 is valid until 8 | valid until 6, then version 6 until 8 |
| `bad-release` deleted at 7, created at 9, between two runs | version 1 is valid until 9 | it did not exist from 7 to 9 |
| `disk-full` created at 2, changed at 4, before the first run | begins at 4 | began at 2 |

So the history depends on when dbt ran: one run over all six batches gives one version per drill. The
current state does not depend on it. While the feed is held, the history is behind as well.

What it does show is exact in time: a version begins and ends at `changed_at`, not at the time of the run.
For this the snapshot reads the deleted drills too, as rows with `is_deleted = true`. dbt's own
`hard_deletes: invalidate` would close a row at the time of the run, and a new insert dated before that run
would then overlap it. In the snapshot a deleted drill has a closed row and an open marker; in
`dim_drill_history` it has only closed rows.

The full history is in the change log, for anybody who needs every state:

```sql
select drill, op, recovery_limit_seconds, changed_at as valid_from,
       lead(changed_at) over (partition by drill order by change_seq) as valid_to
from stg_dim_drill_change_log   -- a row with op = 'delete' is a time without the drill
```

## `dbt_project.yml` additions

```yaml
snapshots:
  +table_type: iceberg          # the setting under `models:` does not reach snapshots
vars:
  change_feed_ignored_batches: []
```

Without the first setting dbt-athena takes its default, `hive`. Its snapshot then drops the table and
creates it again on every run, instead of a `MERGE`. The project-wide choice of `s3_data_naming` has to
cover snapshots too.

## What the owner would have to deploy

Nothing of this exists. All names are proposals.

| What | Proposal |
|---|---|
| Prefix in the raw bucket | `change-feed/dim_drill_changes/`. Not under `incoming/`: the rule of `rl-data-ingest` listens there. No lifecycle rule may delete it while the log could still need it |
| External table | `rl_raw.dim_drill_changes`, not partitioned, JSON SerDe `org.openx.data.jsonserde.JsonSerDe`, location `s3://${raw_bucket}/change-feed/dim_drill_changes/`, columns as in `change_feed.yml` (`changed_at` is `string`) |
| Tables written by dbt | `stg_dim_drill_change_log` in `rl_stg`; `dim_drill`, `dim_drill_history`, `dim_drill_feed_problems` and `snap_dim_drill` in `rl_core`; and the temporary tables of the merge and the snapshot |
| Rights of `rl-data-ci-dbt` | Glue read on `rl_raw.dim_drill_changes`; `s3:GetObject` on the prefix and `s3:ListBucket` limited to it; write and delete for the tables above, if its base policy does not cover them |
| Rights of a producer | `s3:PutObject` on the prefix only, no delete. No existing role has it |

One writer at a time: the log is safe against a repeated run, but two runs side by side are kept apart only
by the concurrency group `dbt-athena` of the workflow. A snapshot has to run regularly; a run that is left
out is history that is lost to it (the log keeps it).

## What was checked, and what was not

`brief-12/tests/test_change_feed.py` on dbt-duckdb: a build after each of the six batches, a build of all at
once, `--full-refresh`, the snapshot rows, and the cases above on the compiled SQL, with 25 random feeds
compared after every batch with a plain Python reference.

**Not tested on Athena:**

- The compiled models only parse in sqlglot's Trino dialect. No query ran, so
  `from_iso8601_timestamp`, `timestamp(6)` in Iceberg and the JSON SerDe are unproven.
- dbt-athena is not installed here. Its `merge` for the log and its snapshot were not even compiled. That its
  snapshot uses `MERGE` for Iceberg was read in its source (branch `main`, not the pinned 1.11.3).
- Whether a value of the wrong type (text in `change_seq`) fails the query or becomes null depends on the
  SerDe. On DuckDB it fails the run.
- Cost and run time. Athena bills at least 10 MB per query, so the size of the feed does not matter.
