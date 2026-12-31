# Service level of rl_serve: what each number means

`tools/service_level.py` prints one Markdown page with the lag, the completeness and the last release of the data
product. This file defines the numbers. It holds no results.

| Command (in `brief-14/`) | What it does |
|---|---|
| `python -m tools.service_level live --profile <your profile>` | Reads the live tables. For the owner: the read-only profile may not start a query. Exit code 1 and no page when no query gave a result. |
| `python -m tools.service_level offline` | Makes the same page from invented fixtures. The title and the first paragraph say so. |
| `python -m tools.service_level sql` | Prints the queries of the live mode, for review. |

The live mode only reads: `SELECT` statements in the workgroup `rl-data-etl`, and two SSM parameters. Athena stores the
query results in the result bucket of that workgroup.

## Status

| Status | Meaning |
|---|---|
| `ok` | The input was read, is fresh enough and shows no fault. |
| `not ok` | The input shows a fault. An old input can still prove one. |
| `unknown` | An input is missing, empty, stale or contradictory, or something is not decided yet. It is not a good result. |
| `info` | A number without a promise to compare it with. |

The status log `rl_ops.ops_batches` is **stale** when its newest row is older than the promised latency. The log cannot
tell a quiet day from a stopped pipeline, so an `ok` that rests on it becomes `unknown`. While the lab is off, `unknown`
is therefore the normal answer.

## Lag

The promise is the `latency` in `contracts/serve/*.odcs.yaml`, today 1 day. While a contract has the status `draft`, the
page calls it a proposal.

| Number | Definition | Source |
|---|---|---|
| Served within the promise | *k* of *n* published batches. A batch is served when the first build that **started** after its publication has **finished**. *n* leaves out batches that still wait within the promise. | `ops_batches`, `ops_releases` |
| Waiting now | Published batches that no finished build has picked up. `not ok` when one has waited longer than the promise. | the same |
| Slowest batch in the pipeline | The largest `lag_seconds`: from landing in the raw bucket to publication. This is the lag before the data product, and nothing is promised for it. | `srv_ingest_lag` |

Only batches whose latest status is `published` count, without the sources `synthetic*`, as in `srv_ingest_lag`.

## Completeness

| Number | Definition | Source |
|---|---|---|
| Delivered objects that are published | *k* of *n* objects that the pipeline registered. The unit is the content (`object_sha256`), so a duplicate, or a second try after an error, does not count twice. The note counts the rest: in quarantine, failed, removed, in flight. | `ops_batches` |
| Published batches that are served | *k* rows in `srv_ingest_lag` of *n* batches that the status log showed as published when the newest build started. `ok` only when the snapshots match the release record too. | `srv_ingest_lag`, `ops_batches`, `ops_releases` |
| Serving tables with rows | *k* of the 5 tables that are not empty, with the newest day in each. It does not say that the rows are recent. | the five `srv_*` tables |

## Last release

| Number | Definition | Source |
|---|---|---|
| Release ID | `serve_release_id` of the release record. | `/rl/data/serve/release` |
| Build finished | `finished_at` of that release. `not ok` when a newer build is recorded. The age of a release is not judged here; the lag does that. | `ops_releases` |
| Metric tool | `open` when the switch is exactly `true` and the record names a valid release, the same rule as in the tool function. `closed` is expected during a build. | both parameters |
| Snapshots that match the record | *k* of 5 tables whose newest Iceberg snapshot is the one in the record. An empty table without a snapshot is `none` in both. | `srv_*$snapshots` |

The parameters are read before and after the queries. If they changed, what depends on the release is `unknown`.

## Why not only from the marts

The brief asks for numbers "read from the marts". They cannot supply all of them:

- No mart and no serving table holds the time of its own build, so the lag needs `ops_releases`.
- `mart_ingest_lag` counts batches by status, but it is as old as the last build. It cannot show a batch that waits for
  the next one, and it includes the synthetic sources. The page reads the log behind it instead.
- `srv_ingest_lag` has no batch ID, so only numbers of batches are compared. One batch too many and one missing would
  cancel out.

## What the page cannot see

- A delivery that never landed. Nothing lists what should have come.
- Events that are missing inside a published batch, or that a model left out on the way to a serving table.
- Rows of a batch that ended in `error` after its events were merged. It counts as failed.
- A correction. When a quarantined batch is replaced by one with other bytes, the first one stays in quarantine in the
  log and still counts as missing.
- When the tool opened. `ops_releases` has the end of the build; `serve_release finish` runs after it and may fail.
- How long the removal of a batch takes to reach the serving tables.
- Failed builds. `ops_releases` has only successful ones; the closed tool is the only sign of a failed one.

## Not verified

As of 2026-12-30 `rl_serve` has a release, but the live mode of this page has not been run. `ops_releases` is a dbt
model of Brief 11 and `ops_batches` a migration of Brief 12; a test checks that their code still has the columns this
page reads. The queries were run on DuckDB and parsed in the
Athena dialect, which proves the syntax only.
