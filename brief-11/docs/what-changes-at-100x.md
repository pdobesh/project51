# What changes at 100 times the volume

Written 2026-12-23, before any live build. **Nothing here was measured on Athena.** A number is a calculation with its
inputs, a local DuckDB figure (marked *local*), or a documented limit. What only a live run can show is marked **to be
measured in B11**, with the file that will hold the answer (`results/lake/`).

## Decision

**Change first: stop reading all raw events in every build.** Give `raw_events()` a window of recent days by default, and
load older days only with an explicit window.

Why first: it breaks first, and it is the largest cost. `stg_events` is incremental in what it *writes*, not in what it
*reads*. Its only filter on old data is `event_id not in (...)`, which is no partition filter
([`stg_events.sql`](../dbt/models/staging/stg_events.sql), lines 23 to 27). Two tests read the same raw data again. The
variables `raw_dt_from` and `raw_dt_to` exist, but `ci/dbt_deploy.sh` (line 49) does not set them.

## Which "100 times"

| Set | Events | Raw bytes | Source |
|---|---|---|---|
| Committed fixtures | 540 | 629,896 | `fixtures/raw/` (126 of the events are generated evaluations) |
| Fixtures x 100 | 54,000 | 62,989,600 | calculation |
| **Volume set** V, to be loaded in B11 | 1,000,127 | 952,977,208 | [`make_volume.json`](../tools/make_volume.json) |
| **V x 100** | 100,012,700 | 95,297,720,800 | calculation |

The set that the tools call `100x` is about 1,500 times the bytes of the fixtures (952,977,208 / 629,896). A literal 100 times
fits under every scan limit. So below, "at V" says what B11 can meet, and "V x 100" what a real platform would meet.

## What breaks, in this order

The limit of `rl-data-etl` is 1,000,000,000 bytes per query ([`athena.tf`](../infra/11-lake/athena.tf), line 4). A query above
it is cancelled and [billed for what it scanned](https://aws.amazon.com/athena/pricing/).

| Reached at about | What | Calculation |
|---|---|---|
| **1.01 x V** | The incremental run of `stg_events` | raw 953,607,104 (V + fixtures) + `event_id` of the table 35,404,942 (*local*) = 989,012,046. Left: 10,987,954 bytes |
| 1.05 x V | Tests `raw_event_has_one_content` and `raw_row_without_event_id` | raw 953,607,104. Left: 46,392,896 bytes, about 48,000 events of 953 bytes |
| 12 x V | A query that reads all columns of a table the size of `stg_events`: rebuild or `OPTIMIZE` of `fct_tool_calls` | 1,000,000,000 / 85,533,134 (*local*, `stg_events`; the fact table is somewhat different) |
| 28 x V | Any query that reads every `event_id`: the merge, `unique` tests | 1,000,000,000 / 35,404,942 |
| 100 days, at any size | One write into a table partitioned by day | [100 partitions per CTAS or INSERT](https://docs.aws.amazon.com/athena/latest/ug/ctas-insert-into.html) |

The first row matters now: after the volume is loaded, a normal build runs about 11 MB below its limit, and Athena's files
will not have exactly the local size. **To be measured in B11** (`build-100x.json`: compare
`largest_scan.bytes` with `scan_limit_bytes`; the dbt log shows which model that query built).

*Local*: DuckDB wrote V with the columns of `stg_events` into one Parquet file with ZSTD, the
[default of Athena for Iceberg](https://docs.aws.amazon.com/athena/latest/ug/compression-support-iceberg.html); sizes are from
`parquet_metadata`. `event_id` and `content_sha256` are 70,820,577 of 85,533,134 bytes, because a hash does not compress.

## Design choices, one by one

### Raw JSON behind partition projection

- **Now:** one NDJSON file per batch under `source=/dt=/batch=`, no crawler. JSON has no columns to skip, so a query pays for
  whole files; [columnar formats load only the needed columns](https://docs.aws.amazon.com/athena/latest/ug/performance-tuning-data-optimization-techniques.html).
- **At 100x:** each full read costs 100 times more. A query without a filter also lists every projected partition: 10 sources x
  85 days (2026-10-01 to 2026-12-24) = 850, and 10 x 815 = 8,150 if `events_first_day` moves to 2024-10-01 for `kb_index`.
  AWS says that such a sparse table
  [is listed on S3 even where it has no data](https://docs.aws.amazon.com/athena/latest/ug/performance-tuning-data-optimization-techniques.html),
  and recommends ordinary partitions when
  [more than half are empty](https://docs.aws.amazon.com/athena/latest/ug/partition-projection.html).
- **Change:** the window above, for the two tests as well. `dt` is the day of the *event*, so the window must be longer than the
  usual delay, and a later batch needs its own window. At V x 100 one day of raw data is about 1.59 GB (95.3 / 60): then
  even one day passes 1 GB, and the load must go batch by batch or the limit must rise.
- **Brief 12**'s pipeline is written to load batch by batch (not run on AWS). With `stg_events_external: true` the model is off, but **the two raw tests still
  run**: they have no such switch.

### Merge on `event_id`

- **Now:** the key makes a second load harmless. The join has no partition predicate, because the model sets no
  `incremental_predicates`; the adapter then joins on the key alone (dbt-athena 1.11.3, `incremental/merge.sql`).
- **At 100x:** a small batch is compared with every `event_id` ever loaded, once in the `not in` and once in the merge. A hash
  has no order, so minimum and maximum values per file cannot exclude files.
- **Change:** a range on `target.occurred_at` with
  [`incremental_predicates`](https://docs.getdbt.com/reference/resource-configs/athena-configs), and the same range in the
  `not in`. Brief 12 plans this for its own merge (`brief-12/PLAN.md`, D12). The price: a repeated event with another
  `occurred_at` outside the range is not seen as a repeat.

### Partition by day, 100 partitions per write

- **Now:** too fine. V has 60 days, so a day of `stg_events` is about 1.4 MB (85,533,134 / 60, *local*). AWS names 128 MB as the
  default Parquet row group and warns that
  [small files outweigh the benefit of the format](https://docs.aws.amazon.com/athena/latest/ug/performance-tuning-data-optimization-techniques.html).
- **At 100x:** right, if the growth comes as more events per day (about 143 MB a day). If it comes as more days, a full
  rebuild passes 100 partitions. It does not fail: the adapter writes a table without partitions first, then one statement
  per 100 partitions (`table/create_table_as.sql`). Each statement reads that helper table, so the scan grows with the batches.
- **Change:** nothing yet. Do not add `event_type` or `source` as a partition without counting: 5 types x 21 days is
  already above 100.

### Fact tables rebuilt in every build

- **Now:** all core tables and marts are `table`. That is simple, and a correction needs no special path.
- **At 100x:** `fct_tool_calls` ([line 5](../dbt/models/core/fct_tool_calls.sql)) reads and writes its full history each time,
  about 8.6 GB at V x 100. No mart reads tool calls (they read evaluations, drills, the batch records of Brief 12
  and the index chunks of Brief 13), so tool calls alone do not make them larger.
- **Change:** make `fct_tool_calls` and `srv_tool_calls` incremental by day; leave the small tables as they are.

### Compaction and snapshots

- **Now:** the weekly care covers only `rl_core` ([`care.tf`](../infra/11-lake/care.tf)). But dbt replaces those tables in every
  build and drops the old ones with their snapshots (`table/table.sql`), so there is little to compact or expire.
- **The table that collects small files is `rl_stg.stg_events`**, and no care covers it. Each merge that adds rows writes at least
  one file per touched day and [a new snapshot](https://docs.aws.amazon.com/athena/latest/ug/querying-iceberg-updating-iceberg-table-data.html).
  It was left out on purpose: `VACUUM` ends time travel after 5 days by default, and Briefs 12 and 14 need old snapshots
  (`reference-data-stack.md`, 7.2, decision 6).
- **At 100x:** more batches mean more files, longer planning and more S3 requests. `OPTIMIZE` is
  [charged by the data it scans](https://docs.aws.amazon.com/athena/latest/ug/optimize-statement.html), runs here without `WHERE`
  ([`table_care.asl.json.tftpl`](../infra/11-lake/table_care.asl.json.tftpl)) and has the same 1 GB limit. It would be cancelled
  exactly when it is needed.
- **Change:** `OPTIMIZE rl_stg.stg_events` with a `WHERE` on recent days. It keeps old snapshots; only `VACUUM` removes
  them. Before `VACUUM`, set `vacuum_max_snapshot_age_seconds` to the time that recovery needs.

### Tests that scan whole tables

- **Now:** the project had 131 data tests (offline manifest, 2026-12-23; not recounted since). At this size each costs at most the minimum.
- **At 100x:** the tests of `stg_events` and of the views over it read whole columns of the full history in every build. Two of
  them read a hash column of about 3.5 GB at V x 100. `no_free_text` reads every text column of a table.
- **Change:** a [`where`](https://docs.getdbt.com/reference/resource-configs/where) on recent days, and a full run now and
  then. dbt ignores `where` for tests written as SQL files, so those need the window in their own text. The price:
  `unique` then proves uniqueness only inside the window.

### Scan limits

- **Now:** 1 GB for builds and 100 MB for pull requests. They stop mistakes.
- **At V:** a pull request that changes `stg_events` builds it new from the raw events of main, about 954 MB, and is cancelled.
  `ci/dbt_pr.sh` (line 46) leaves out `tag:volume`, but only `srv_tool_calls` has that tag.
- **Change:** let a pull request build read a few days. Raise a limit only after the reads have a window: a higher limit
  hides the missing filter. Whether the 100 MB limit really cancels: **to be measured in B11** (`scan-limit.json`).

## Costs

Prices: `eu-north-1`, AWS Price List API, read 2026-12-23 ([`reference-data-stack.md`](../../reference-data-stack.md), section 3).
Athena 5 USD per TB, at least 10 MB per query; S3 Standard 0.023 USD per GB-month. 1 TB is 1024^4 bytes, as in
`tools/pr_comment.py`.

| What | Fixtures | V | V x 100 |
|---|---|---|---|
| Three raw reads in one build (`stg_events` with its `event_id` lookup, two tests) | 3 x 10 MB = 0.00014 USD | 2,896,226,254 bytes = 0.013 USD | 1.32 USD, if no limit stopped them |
| The same, 30 builds a month | 0.004 USD | 0.40 USD | 39.51 USD |
| Raw data in S3, a month | below 0.01 USD | 0.02 USD | 2.04 USD |

- **Reading costs more than storing.** One window on the raw reads saves more than any change of the storage format.
- Raw and lake have no lifecycle rule; only the results bucket has one (`infra/11-lake/main.tf`). At V x 100 that is a
  decision about retention, not about cost.
- The whole build: **to be measured in B11** (`build-1x.json`, `build-100x.json`).

## What the small size hides

1. **The minimum hides the growth.** A query on 0.6 MB is billed as 10 MB. At 100 times the data (60.07 MB, billed as 61) it
   costs 6 times more, not 100. After that, cost follows the data. A cheap build today proves nothing about the slope.
2. **At the minimum, the number of queries is the cost.** 131 tests x 10 MB = 0.006 USD, more than one full read of V (0.004 USD).
   With more data this turns around.
3. **The volume set is too tidy.** It has one event type, one file per day, and 60 days (October and November) that no real event
   shares. Iceberg [skips files by the bounds of a column](https://iceberg.apache.org/docs/latest/performance/), so a filter on
   `event_type` can skip all generated files. In real growth every day holds all types, and `fct_drill_runs` may have to
   read the `payload` of tool calls. B11 will not show this.
4. **It does not test the merge.** Nothing arrives late or twice in V, and it comes in few large loads, so it makes no
   small-file problem either.
5. **Time limits are far away.** A DML query may run
   [30 minutes, and `eu-north-1` allows 20 active ones](https://docs.aws.amazon.com/general/latest/gr/athena.html), shared by all
   briefs. Whether run time grows with the data: **to be measured in B11** (`engine_seconds` in both build files).

## Order of work

1. A window on `raw_events()` and its two tests; older days only with explicit dates.
2. A range on `occurred_at` in the merge and in the `not in`.
3. `where` on the tests of `stg_events` and its views.
4. `fct_tool_calls` and `srv_tool_calls` incremental.
5. `OPTIMIZE` of recent days of `stg_events`.
6. Only then new scan limits, set from measured sizes.

Not needed for this: another engine, another table format, or finer partitions.
