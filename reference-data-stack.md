# Reference: data stack of project51 (Briefs 11 to 15)

> **Status: approved by the owner on 2026-12-23 and in force**, with the recommendations of section 7.2.

Binding settings (Region, Terraform and provider pins, tags, backend, GitHub, trust policies) are in
[`docs/lab-settings.md`](docs/lab-settings.md). This document links to them and does not repeat
them; where the two differ, the settings win.

**How to read the sources.** Every fact was checked on 2026-12-23 and carries one of these marks:

| Mark | Meaning |
|---|---|
| link | the official page or the source code that says it |
| `[account]` | read from the lab account in `eu-north-1` with the read-only profile |
| `[price list]` | AWS Price List API, `pricing:GetProducts` |
| `[not verified]` | no source found, or only a live run can show it; listed again in section 7 |

---

## 1. Versions and pins

### 1.1 Pins

| Component | Pin | Released | Source |
|---|---|---|---|
| Python | 3.12 (`.python-version`) | | [`docs/lab-settings.md`](docs/lab-settings.md) |
| dbt-core | 1.12.8 | 2026-12-02 | [PyPI](https://pypi.org/project/dbt-core/1.12.8/) |
| dbt-athena | 1.11.3 | 2026-12-03 | [PyPI](https://pypi.org/project/dbt-athena/1.11.3/) |
| dbt-duckdb | 1.12.0 | 2026-12-14 | [PyPI](https://pypi.org/project/dbt-duckdb/1.12.0/) |
| dbt-adapters | 1.25.0 | 2026-12-03 | [PyPI](https://pypi.org/project/dbt-adapters/1.25.0/) |
| duckdb | 2.0.1 | 2026-11-20 | [PyPI](https://pypi.org/project/duckdb/2.0.1/) |
| sqlglot | 30.41.0 | 2026-12-17 | [PyPI](https://pypi.org/project/sqlglot/30.41.0/) |
| Terraform, AWS provider | see the settings | | [`docs/lab-settings.md`](docs/lab-settings.md) |

There is no dbt-athena 1.12: the newest release is 1.11.3. `dbt-athena-community` 1.11.3 only requires
`dbt-athena==1.11.3` ([PyPI](https://pypi.org/project/dbt-athena-community/1.11.3/)); do not install it.

### 1.2 dbt-athena 1.11.3 and dbt-core 1.12 are allowed together

Declared ranges, from the package metadata on PyPI:

| Package | Requires |
|---|---|
| dbt-athena 1.11.3 | `dbt-core <2.0,>=1.8.0rc1`, `dbt-adapters <2.0,>=1.24.6`, `dbt-common <2.0,>=1.0.0`, `pyathena <3.35,>=2.25`, `mmh3 <4.2.0,>=4.0.1`, `tenacity <10.0,>=8.2`, `boto3 >=1.28` |
| dbt-duckdb 1.12.0 | `dbt-core >=1.8.0`, `dbt-adapters <2,>=1`, `dbt-common <2,>=1`, `duckdb >=1.1.0`, Python `>=3.11` |
| dbt-core 1.12.8 | `dbt-adapters <2.0,>=1.24.5`, `dbt-common <2.0,>=1.37.5`, `protobuf <8.0,>=6.0`, `dbt-core-experimental-parser <3,>=2.0.11` |
| dbt-adapters 1.25.0 | `protobuf <7.0,>=6.0` |

The full set for Python 3.12 on Linux (71 packages) was compared range by range: no conflict. The
shared upper bound that matters is `protobuf <7.0`. On 2026-12-23 both sets were installed on Linux with
hashes (`brief-11/requirements-ci.txt`, `requirements-athena.txt`): `pip check` finds no conflict, both
adapters import under dbt-core 1.12.8, and a small project builds on DuckDB. `dbt parse` and `dbt debug`
with the target `athena` are the first step of phase A4 `[not verified]`.

**One package needs attention.** `dbt-core` 1.12 requires `dbt-core-experimental-parser`. PyPI has no
wheel for it, only a source archive whose build step downloads a wheel from the GitHub releases of dbt
and checks its SHA-256 against a list inside the archive
([PyPI](https://pypi.org/project/dbt-core-experimental-parser/2.0.15/), file `_dbt_sa_build/__init__.py`).
Consequences for CI:

- `pip install --only-binary=:all:` fails. `--require-hashes --no-deps` works, and the hash of the
  archive also covers the downloaded wheel, but the build requirement `packaging>=24` would be fetched
  without a hash. So CI installs the pinned `packaging` first (tried on Linux, 2026-12-23):

  ```bash
  awk '/^packaging==/{p=1} p{print} p&&!/\\$/{exit}' requirements-ci.txt > "$RUNNER_TEMP/build-backend.txt"
  pip install --require-hashes --no-deps --only-binary=:all: -r "$RUNNER_TEMP/build-backend.txt"
  pip install --require-hashes --no-deps --no-build-isolation --only-binary=:all: \
    --no-binary=dbt-core-experimental-parser -r requirements-ci.txt
  ```

- The job needs the network to GitHub, not only to PyPI. On Linux the program is a download of 56 MB and
  takes 176 MB installed (277 MB on Windows). Pip's cache keeps the built wheel, but pip then checks only
  the recorded hash of the archive, not the wheel: no job with other code may write that cache.

---

## 2. Limits and behaviour

### 2.1 Athena

| Fact | Value | Source | What it means here |
|---|---|---|---|
| Iceberg format | Athena "only creates and operates on Iceberg v2 tables" | [Query Iceberg tables](https://docs.aws.amazon.com/athena/latest/ug/querying-iceberg.html) | No v3 tables in the lake. |
| Engine | `primary` is set to `AUTO`, effective version 3 | `[account]` | Set `Athena engine version 3` in every workgroup, never `AUTO`. |
| DuckDB engine (preview) | us-west-2, us-east-1, us-east-2, eu-west-1, ap-northeast-1; not `eu-north-1` | [Regions and availability](https://docs.aws.amazon.com/athena/latest/ug/duckdb-availability.html) | Not usable here. |
| Partitions per write | 100 per `CREATE TABLE AS`, 100 per `INSERT INTO`; error `HIVE_TOO_MANY_OPEN_PARTITIONS` | [Work around the 100 partition limit](https://docs.aws.amazon.com/athena/latest/ug/ctas-insert-into.html) | The windows of at most 60 days in B11 (`dt` as the only partition) stay below it. The page does not name `MERGE`, but dbt-athena handles the same error for it (`incremental/merge.sql`), so treat `MERGE` as limited too. This matters for Brief 12, which merges without dbt. |
| Billing | per byte scanned, rounded up to the next MB, at least 10 MB per query; DDL and failed queries are free | [Athena pricing](https://aws.amazon.com/athena/pricing/) | `CREATE TABLE AS` scans data and is billed. |
| Cancelled query | billed for the data scanned until it was cancelled | [Athena pricing](https://aws.amazon.com/athena/pricing/), [data usage controls](https://docs.aws.amazon.com/athena/latest/ug/workgroups-setting-control-limits-cloudwatch.html) | The limit test of B11 costs money. |
| Scan limit per query | one per workgroup, 10 MB to 7 EB; API field `BytesScannedCutoffPerQuery`, at least 10,000,000 | [data usage controls](https://docs.aws.amazon.com/athena/latest/ug/workgroups-setting-control-limits-cloudwatch.html), [API](https://docs.aws.amazon.com/athena/latest/APIReference/API_WorkGroupConfiguration.html) | 1 GB, 200 MB and 100 MB are valid. Partial results may stay in S3 after a cancellation. |
| Active DML queries | 20 in `eu-north-1`, running and queued together; adjustable | [Endpoints and quotas](https://docs.aws.amazon.com/general/latest/gr/athena.html), `[account]` | Shared by all workgroups, so by dbt, the pipeline, drills and tools. Keep dbt `threads` at 4 or less. |
| Active DDL queries | 20 | same | |
| DML timeout | 30 minutes | same | |
| `StartQueryExecution` | 20 per second | `[account]` | |
| Query text | at most 262,144 bytes | [Service quotas](https://docs.aws.amazon.com/athena/latest/ug/service-limits.html) | |
| Underscore in `LOCATION` | AWS says not to use one, but its own Iceberg example does (`table_ctas/`) | [Table location](https://docs.aws.amazon.com/athena/latest/ug/tables-location-format.html), [engine version 3](https://docs.aws.amazon.com/athena/latest/ug/engine-versions-reference-0003.html) | Paths such as `tables/rl_stg/stg_events/` have one. Probe C8 uses such a path on purpose. |
| Enforced result location | a CTAS with `external_location` fails; an Iceberg CTAS uses `location`, which is required | [CREATE TABLE AS](https://docs.aws.amazon.com/athena/latest/ug/create-table-as.html) | See 2.3: every model on Athena must be Iceberg. |
| Managed query results | results kept 24 hours at no cost; read with `athena:GetQueryResults` on the workgroup | [Managed query results](https://docs.aws.amazon.com/athena/latest/ug/managed-results.html) | Brief 14's workgroup needs no result bucket. The page names no Region limit; the probe checks it. |
| Metadata tables | `"<table>$snapshots"`, `$history`, `$files`, `$partitions`, `$manifests`, `$refs` | [Query table metadata](https://docs.aws.amazon.com/athena/latest/ug/querying-iceberg-table-data.html) | Snapshot IDs for Briefs 12 and 14. |

Athena reads Iceberg tables only through the Glue Data Catalog
([Query Iceberg tables](https://docs.aws.amazon.com/athena/latest/ug/querying-iceberg.html)).

### 2.2 Partition projection and the JSON SerDe

| Fact | Source | What it means here |
|---|---|---|
| `enum`: `projection.source.values` is a comma-separated list, white space counts. No fixed limit; AWS recommends "a few dozen or less", and the table metadata must stay under about 1 MB compressed. | [Supported types](https://docs.aws.amazon.com/athena/latest/ug/partition-projection-supported-types.html) | Generate the list from `brief-11/collectors/sources.yaml`, without spaces. |
| `date`: `range` and `format` are required and must use the same format; `NOW` and offsets such as `NOW+1DAYS` work; dates are generated in UTC. | same | `projection.dt.format = yyyy-MM-dd`, `dt` in UTC. |
| A value outside the enum or the date range gives **no error and no rows**. | [Considerations](https://docs.aws.amazon.com/athena/latest/ug/partition-projection.html) | A new source or an old `dt` disappears silently. `load_raw.py` must refuse a source or day that the table does not project. |
| Many empty partitions are slow; above one half, AWS recommends ordinary partitions. | same | Start the date range at the first real day, not at 2020. Queries always filter `source` and `dt`. |
| Projection works only for queries through Athena, and `SHOW PARTITIONS` does not list projected partitions. | same | |
| A custom path (`storage.location.template`) needs a placeholder for every partition column. | [Custom locations](https://docs.aws.amazon.com/athena/latest/ug/partition-projection-setting-up.html) | Not needed: `incoming/source=<s>/dt=<d>/` is the standard layout. |

**Can a nested object be read into a `string` column?** Yes, according to two official examples:

- OpenX SerDe: the table for GuardDuty findings declares the objects `resource` and `service` as `string`
  and reads them with `json_extract_scalar`
  ([GuardDuty](https://docs.aws.amazon.com/athena/latest/ug/querying-guardduty.html)).
- Hive JSON SerDe: "`requestparameters`, `responseelements`, and `additionaleventdata` are listed as type
  STRING in the query, but are STRUCT data type used in JSON"
  ([CloudTrail](https://docs.aws.amazon.com/athena/latest/ug/create-cloudtrail-table.html); that table
  uses a CloudTrail input format, so the OpenX example is closer to ours).

So `rl_raw.events` can have the columns of the envelope with `payload string`, and
`json_extract(payload, '$.field')` works as Brief 12 expects. Two limits:

- The OpenX SerDe has `case.insensitive = true` by default
  ([OpenX](https://docs.aws.amazon.com/athena/latest/ug/openx-json-serde.html)), and the GuardDuty page
  tells the reader to keep all JSON keys in lower case. **Keys in `payload` must be lower case with
  underscores, on every level.** `data-interfaces-v1.md` requires it (section 1, rule 5).
- No page promises the exact text: key order, spaces, number format, `null` against a missing key. Do not
  hash `payload` in Athena; use `content_sha256` from the collector. Probe C6 records the text.

### 2.3 dbt-athena 1.11.3

| Fact | Source |
|---|---|
| Default `table_type` is `hive`. Iceberg needs `table_type: iceberg`. | [Athena configurations](https://docs.getdbt.com/reference/resource-configs/athena-configs) |
| On Iceberg the strategies are `append`, `merge` and `microbatch`; `insert_overwrite`, the default, is refused. `microbatch` runs as `merge` and also needs `unique_key`. | same; [package source](https://pypi.org/project/dbt-athena/1.11.3/), `incremental/helpers.sql`, `incremental/incremental.sql` |
| `incremental_predicates`, `update_condition`, `delete_condition` and `insert_condition` need the prefixes `src.` and `target.`. | [Athena configurations](https://docs.getdbt.com/reference/resource-configs/athena-configs) |
| Location: `external_location`, else `s3_data_dir` with `s3_data_naming`, else `<s3_staging_dir>/tables/`. | same |
| Default naming is `schema_table_unique`: `{s3_data_dir}/{schema}/{table}/{uuid4}/`. | package source, `connections.py` |
| An Iceberg model with `materialized: table` stops with an error unless the naming contains `unique`. | package source, `table/create_table_as.sql` |
| In a workgroup with an enforced result location, a **Hive** table is written to the results bucket and `s3_data_dir` is ignored. An Iceberg table keeps its `location`. | package source, `table/create_table_as.sql`, which is clearer than the note in [Athena configurations](https://docs.getdbt.com/reference/resource-configs/athena-configs) |
| More than 100 partitions: the adapter catches the error and writes in batches; a first build goes through a table `<table>__tmp_not_partitioned`. | package source, `table/create_table_as.sql`, `incremental/helpers.sql`, `incremental/merge.sql` |
| A seed is uploaded to S3 as a file, so 262,144 bytes is **not** its limit. The limit applies only with `seed_by_insert: true`, because the rows are then part of the query text. | [Athena configurations](https://docs.getdbt.com/reference/resource-configs/athena-configs), [quota](https://docs.aws.amazon.com/athena/latest/ug/service-limits.html) |

Rules that follow:

1. Set `+table_type: iceberg` for the whole project. One forgotten model would be a Hive table in the
   results bucket, whose lifecycle deletes the data after 7 days. A CI test on the manifest checks it.
2. Keep `s3_data_naming: schema_table_unique`. A table path ends with a random ID that changes when the
   table is rebuilt, so IAM policies and other briefs must use the prefix `<...>/<database>/<table>/`, never
   a full location.

**Temporary tables (claim of Brief 12: confirmed, and it also holds for `merge` and `table`).** From the
package source, `incremental/incremental.sql`, `table/table.sql`, `adapters/relation.sql`:

| Model | Helper table | When |
|---|---|---|
| incremental `append` or `merge` | `<table>__dbt_tmp` | every run after the first; not on the first build |
| incremental, full refresh | with the naming above, the table is dropped and built again | `--full-refresh` |
| `table` | `<table>__ha`, then the old table is renamed to `<table>__bkp` | every run after the first |

- Database: the same as the model's, unless the model sets `temp_schema`. Then dbt runs
  `create schema if not exists` for it.
- S3 path: `s3_tmp_table_dir` if set, else `s3_data_dir`, with the same naming. For `ops_releases`:
  `tables/rl_ops/ops_releases__dbt_tmp/<uuid>/`. `__ha` is written under the path of the real table.
- Removal: `drop_relation` deletes the objects through the S3 API and the table through
  `glue:DeleteTable`. With `native_drop: true` it runs `DROP TABLE` in Athena instead.

So `rl-data-ci-dbt` needs, on every database it builds, `glue:CreateTable`, `GetTable`, `UpdateTable`,
`DeleteTable`, and on the prefix `s3:PutObject`, `GetObject`, `DeleteObject`, plus `s3:ListBucket`. For
`rl_ops` the delete rights can be limited to `ops_releases*` in Glue and `tables/rl_ops/ops_releases*` in
S3; the ops tables of Brief 12 stay out of reach. The adapter also calls `athena:GetWorkGroup`,
`glue:GetTableVersions` and `glue:DeleteTableVersion` (`impl.py`).

### 2.4 Table care

| Fact | Source |
|---|---|
| `OPTIMIZE <table> REWRITE DATA USING BIN_PACK [WHERE ...]`; the filter may use only partition columns; billed by the data scanned during the rewrite. | [OPTIMIZE](https://docs.aws.amazon.com/athena/latest/ug/optimize-statement.html) |
| `VACUUM <table>` expires snapshots and removes orphan files; engine version 3 only; S3 requests are charged. | [VACUUM](https://docs.aws.amazon.com/athena/latest/ug/vacuum-statement.html) |
| Defaults: `vacuum_max_snapshot_age_seconds` 432,000 (5 days), `vacuum_min_snapshots_to_keep` 1, `vacuum_max_metadata_files_to_keep` 100. | same |
| Without `s3:DeleteObject`, `VACUUM` succeeds but deletes nothing. | same |
| After expiry there is no time travel to the snapshot. | same |
| The table must be in a folder, not in the root of a bucket. | same |

The recovery drill of Brief 12 and the pinned release of Brief 14 read old snapshots. With the defaults a
weekly `VACUUM` removes every snapshot older than 5 days, except the newest one. See decision 6.

### 2.5 S3, IAM, Step Functions

| Fact | Source | What it means here |
|---|---|---|
| `If-None-Match: *` works for `PutObject`, `CompleteMultipartUpload` and `CopyObject`, needs only `s3:PutObject`, and in a versioned bucket checks the current version. | [Conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html) | `load_raw.py` and `send_batch.py`. If the current version is a delete marker, treat the result as unknown `[not verified]`. |
| Inline policies of one role: 10,240 characters together, white space not counted. Managed policy: 6,144 each, 20 per role in this account. Trust policy: 2,048. | [IAM quotas](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_iam-quotas.html), `[account]` | See decision 3. |
| The AWS provider 6.75.0 calls `ValidateStateMachineDefinition` in every plan that changes `definition`, and an error stops the plan. (Claim of Brief 12: confirmed.) | [`state_machine.go`, `stateMachineDefinitionValidate`](https://github.com/hashicorp/terraform-provider-aws/blob/v6.75.0/internal/service/sfn/state_machine.go#L574) | `rl-data-ci-plan` and `rl-data-ci-apply` both need it. |
| `states:ValidateStateMachineDefinition` has no resource type, so only `"Resource": "*"` works. (Confirmed.) | [Authorization reference](https://docs.aws.amazon.com/service-authorization/latest/reference/list_awsstepfunctions.html), [service-level permissions](https://docs.aws.amazon.com/step-functions/latest/dg/concept-create-iam-advanced.html) | A separate statement. Next to actions limited to `stateMachine:rl-data-*` it grants nothing. |
| Scheduled EventBridge rules still work but are marked as legacy; AWS recommends EventBridge Scheduler. | [Scheduled rules](https://docs.aws.amazon.com/eventbridge/latest/userguide/eb-create-rule-schedule.html) | Usable as the fallback of Briefs 11 and 12. |

### 2.6 Where the assignment and the documentation differ

| Assignment, settings or plan | Documentation or source | Effect |
|---|---|---|
| "Seeds are limited to 262,144 bytes" | Only with `seed_by_insert: true`; by default a seed is uploaded as a file (2.3). | No limit to design around. |
| Tables live under `tables/<database>/<table>/` | The adapter adds `/<uuid>` (2.3). | Policies and other briefs use the prefix, never the full path. |
| dbt builds Iceberg tables | The adapter's default is Hive, which here means the 7-day results bucket (2.3). | `+table_type: iceberg` for the whole project, with a test. |
| `ops_releases` is an `append` model | Every run after the first also creates and drops `ops_releases__dbt_tmp` (2.3). | `rl-data-ci-dbt` needs delete rights for it in Glue and S3. |
| One inline policy per role | 10,240 characters per role, fixed (2.5). | Too small for `rl-data-ci-apply`; decision 3. |
| CI installs with hashes | One package of dbt-core 1.12 downloads its wheel from GitHub during the install (1.2). | Network and cache in CI; decision 2. |

These statements of the assignment agree with the documentation: Iceberg v2, 100 partitions per write, the
10 MB minimum, cancelled queries are billed, DDL is free, the three Iceberg strategies, `unique_key` for
`merge`, the prefixes `src.` and `target.`.

---

## 3. Prices in `eu-north-1`

All prices are from the AWS Price List API `[price list]`, read 2026-12-23 with the read-only profile, in
USD. "Published" is `publicationDate` of the price list.

| Item | Price | Published |
|---|---|---|
| Athena SQL, data scanned | 5.00 per TB | 2026-12-01 |
| S3 Standard, first 50 TB | 0.023 per GB-month | 2026-12-14 |
| S3 PUT, COPY, POST, LIST | 0.005 per 1,000 | 2026-12-14 |
| S3 GET and other | 0.004 per 10,000 | 2026-12-14 |
| Step Functions Standard | 0.025 per 1,000 state transitions | 2026-12-10 |
| EventBridge Scheduler | first 14 million invocations a month free, then 1.09 per million | 2026-12-10 |
| Cost Explorer API | 0.01 per request (billed in `us-east-1`) | 2026-09-11 |
| Glue Data Catalog | 1.00 per 100,000 objects a month, 1.00 per million requests, before any free tier | 2026-12-15 |
| S3 Vectors, storage | 0.06 per GB-month | 2026-12-14 |

A query at the 10 MB minimum costs about 0.00005 USD; a query stopped at the 1 GB limit about 0.005 USD.

Not read: Titan Text Embeddings V2, Nova Lite, DynamoDB, Lambda, AgentCore and the request prices of S3
Vectors. Briefs 13 and 14 need them before their cost estimates `[not verified]`.

---

## 4. Names

**The names in this section were approved as a whole on 2026-12-23.** None of them exists in the account
yet, unless the row says "exists". Column "From": `BRIEF` = the name is in an assignment, `plan` = a session
made it up. The account ID is always `<account>` here and
`${account_id}` in templates.

Read 2026-12-23 `[account]`: no `rl-data-*` bucket, workgroup, state machine, event rule or DynamoDB table
exists, no Glue database and no vector bucket, so nothing collides.

### 4.1 Buckets

| Name | Owner | From | Notes |
|---|---|---|---|
| `rl-data-raw-<account>-eu-north-1` | 11 | plan | versioned, EventBridge notifications on |
| `rl-data-lake-<account>-eu-north-1` | 11 | plan | Iceberg tables, manifests |
| `rl-data-athena-results-<account>-eu-north-1` | 11 | plan | lifecycle 7 days; nothing that must last |
| `rl-data-kb-<account>-eu-north-1` | 13 | plan | S3 **vector** bucket |
| `rl-data-kb-docs-<account>-eu-north-1` | 13 | plan | documents and embedding cache |
| `rl-data-probe-<account>-eu-north-1` | 11 | plan | temporary, only while the probe runs |
| `tfstate-<account>-eu-north-1` | shared | exists | see [`docs/lab-settings.md`](docs/lab-settings.md) |

### 4.2 Prefixes

| Bucket | Prefix | Owner | Who writes |
|---|---|---|---|
| raw | `incoming/source=<name>/dt=<yyyy-MM-dd>/batch=<batch_id>/events.ndjson` | 11 | `load_raw.py` (11), `send_batch.py` (12) |
| raw | `quarantine/` | 12 | state machine `rl-data-ingest` |
| lake | `tables/<database>/<table>/<uuid>/` | 11 | dbt (`s3_data_dir` = `s3://<lake>/tables/`) |
| lake | `tables/rl_ops/<table>/` | 12 | migrations of Brief 12; `ops_releases` by dbt (11) |
| lake | `pr/<number>/` | 11 | `rl-data-ci-pr` only |
| lake | `ops/manifests/main/manifest.json` | 11 | `dbt-deploy.yml` |
| lake | `ops/proposals/brief-15/` | 15 | Brief 15 |
| lake | `serve/` | 14 | dbt models of `rl_serve` |
| athena-results | `etl/`, `ci/` | 11 | Athena, one prefix per workgroup |
| athena-results | `ingest/` | 12 | Athena |
| kb-docs | `docs/`, `cache/`, `kb/manifests/` | 13 | `kb-release.yml` |

`batch_id` is 16 lower-case hex characters. By calculation about 1 in 100 random ones holds 12 digits in a
row, which a simple account-ID mask would damage. Mask 12 digits only when no hex character stands next to
them.

### 4.3 Glue databases and tables that are not ordinary dbt models

| Name | Owner | From | Created by |
|---|---|---|---|
| `rl_raw`, `rl_stg`, `rl_core`, `rl_mart`, `rl_ops` | 11 | BRIEF | Terraform, `11-lake` |
| `rl_pr_<number>` | 11 | BRIEF | `dbt-pr.yml`; removed when the pull request closes |
| `rl_serve` | 14 | BRIEF | Terraform, `14-serve` |
| `rl_probe` | 11 | plan | temporary, the probe |
| `rl_raw.events` | 11 | BRIEF | Terraform, external table with projection |
| `rl_raw.quarantine_events` | 12 | plan | Brief 12 |
| `rl_stg.stg_events` | 11, then 12 | BRIEF | dbt; Brief 12 takes over the writes |
| `rl_ops.ops_releases` | 11 | plan | dbt `append` model, run on its own after a successful `dbt build`. One row per successful build: `release_id`, `dbt_invocation_id`, `source_commit`, `started_at`, `finished_at` (UTC, start and end of the build) |
| `rl_ops.ops_batches`, `ops_dq_results`, `ops_quarantine` | 12 | BRIEF | migrations of Brief 12 |
| `rl_ops.v_batch_status` | 12 | plan | migrations of Brief 12 |
| `rl_ops.ops_actions` | 15 | BRIEF | migration in `brief-15/ops/migrations/` (SHOULD) |

### 4.4 Athena workgroups

| Name | Owner | From | Scan limit per query | Results |
|---|---|---|---|---|
| `rl-data-etl` | 11 | BRIEF | 1 GB | `etl/`, enforced |
| `rl-data-ci` | 11 | BRIEF | 100 MB | `ci/`, enforced |
| `rl-data-ingest` | 12 | BRIEF | 200 MB | `ingest/`, enforced |
| `rl-data-agent` | 14 | BRIEF | 100 MB | managed query results |
| `rl-data-probe`, `rl-data-probe-managed` | 11 | plan | 10 MB | temporary, the probe |

All of them: engine version 3 set explicitly, CloudWatch metrics on.

### 4.5 IAM roles, path `/rl/data/`

| Role | Owner | From | Who assumes it |
|---|---|---|---|
| `rl-data-ci-plan` | 11 | BRIEF | GitHub OIDC: pull request and `main` |
| `rl-data-ci-apply` | 11 | BRIEF | GitHub OIDC: environment `data` |
| `rl-data-ci-pr` | 11 | BRIEF | GitHub OIDC: pull request |
| `rl-data-ci-dbt` | 11 | BRIEF | GitHub OIDC: environment `data`, `dbt-deploy.yml` |
| `rl-data-table-care` | 11 | plan | Step Functions |
| `rl-data-events-care` | 11 | plan | EventBridge Scheduler; starts the table care (`brief-11/PLAN.md`, 10.2 and 10.6) |
| `rl-data-sfn-ingest` | 12 | plan | Step Functions |
| `rl-data-fn-validate`, `rl-data-fn-diagnose` | 12 | BRIEF | Lambda |
| `rl-data-events-ingest` | 12 | plan | EventBridge and EventBridge Scheduler |
| `rl-data-operator` | 12 | BRIEF | the owner (`owner_operator`) |
| `rl-data-ci-index` | 13 | BRIEF | GitHub OIDC: environment `data`, `kb-release.yml` |
| `rl-data-fn-kb-search` | 13 | BRIEF | Lambda |
| `rl-data-agent`, `rl-data-eval` | 14 | BRIEF | the owner's read-only identity |
| `rl-data-tool-metric` | 14 | BRIEF | Lambda |
| `rl-data-gateway` | 14 | BRIEF | AgentCore |
| `rl-data-tool-evidence` | 15 | plan | Lambda |
| `rl-data-ci-action` | 15 | BRIEF | GitHub OIDC: environment `data-ops`, `data-action.yml` (SHOULD) |
| `rl-data-action` | 15 | plan | Step Functions, only the state machine `rl-data-action` (SHOULD) |

### 4.6 Terraform state keys

| Order | Stack | Key in the state bucket | Needs |
|---|---|---|---|
| 1 | `brief-11/bootstrap` | `project51/brief-11/bootstrap/terraform.tfstate` | |
| 2 | `brief-11/infra/11-lake` | `project51/brief-11/11-lake/terraform.tfstate` | 1 |
| 3 | `brief-12/infra/12-ingest` | `project51/brief-12/12-ingest/terraform.tfstate` | 2 |
| any after 1 | `brief-13/infra/13-kb` | `project51/brief-13/13-kb/terraform.tfstate` | 1 |
| 4 | `brief-14/infra/14-serve` | `project51/brief-14/14-serve/terraform.tfstate` | 2, 3; before the first `rl_serve` model |
| 5 | `brief-15/infra/15-triage` | `project51/brief-15/15-triage/terraform.tfstate` | 2, 3, 4 |
| 6 | `brief-15/infra/15-action` | `project51/brief-15/15-action/terraform.tfstate` | 2, 3 |

A stack reads another one by name through data sources, never through `terraform_remote_state`.

### 4.7 Other names

| Kind | Name | Owner | From |
|---|---|---|---|
| SSM parameter | `/rl/data/kb/index_live`, `/rl/data/kb/enabled` | 13 | BRIEF |
| SSM parameter | `/rl/data/agent/enabled` | 14 | BRIEF |
| SSM parameter | `/rl/data/serve/release` | 14 | plan |
| SSM parameter | `/rl/data/gateway/id`, `/rl/data/gateway/policy-engine-id` | 14 | plan |
| GitHub environment | `data` | 11 | BRIEF |
| GitHub environment | `data-ops` | 15 | BRIEF (SHOULD) |
| Tags | see [`docs/lab-settings.md`](docs/lab-settings.md) | | |
| State machine | `rl-data-table-care` | 11 | plan, new here |
| State machine | `rl-data-ingest` | 12 | BRIEF |
| State machine | `rl-data-freshness`, `rl-data-unpublish` (Q6 of Brief 12, accepted 2026-12-23) | 12 | plan |
| State machine | `rl-data-action` | 15 | BRIEF (SHOULD) |
| EventBridge rule | `rl-data-ingest`; `rl-data-freshness` only if Scheduler is refused | 12 | plan |
| Schedule, in the group `default` | `rl-data-freshness` | 12 | plan |
| DynamoDB table | `rl-data-locks` | 12 | BRIEF |
| DynamoDB table | `rl-data-agent-budget` | 14 | plan |
| Lambda | same name as its role; also `rl-data-fn-boundary` | 12 to 15; 14 | plan |
| AgentCore gateway, policy engine | `rl-data-tools`, `rl_data_tools` | 14 | BRIEF |
| Vector index | `rl-kb-v<n>`; temporary `rl-kb-x-<purpose>` | 13 | BRIEF; plan |
| Log group | `/aws/lambda/<function>` | each | plan |
| Workflow concurrency | `tf-<stack>`, `dbt-athena`, `dbt-pr-<number>`; `kb-release`; `data-action`, `evals-data-<ref or commit>` | 11; 13; 15 | plan |
| Template variables | `partition`, `region`, `account_id`, `raw_bucket`, `lake_bucket`, `results_bucket`, `state_bucket` | 11 | plan |
| Template variables, asked for | `kb_vector_bucket`, `kb_docs_bucket` | 13 | plan |

**Values of `source`.** The only list is `brief-11/collectors/sources.yaml`; Terraform reads it for the projection
(section 2.2). Brief 12 takes these values over, see decision 5:

| Value | Content | Asked for by |
|---|---|---|
| `drills_b03`, `drills_b04` | drill results | 11 |
| `evals_b10` | evaluation results | 11 |
| `agent_b05`, `agent_b06`, later `agent_b10` | agent runs; the other repositories hold only copies (`data-interfaces-v1.md`, I1) | 11 |
| `synthetic_volume` | the generated million events (the plan gives no name; new here) | 11 |
| `synthetic_drills` | faulty batches of the data drills | 12 |
| `data_drill_results` | results of the data drills | 12, 14 |
| `kb_index` | chunks of a knowledge index version; nothing loads it yet. Its events can be years old, outside the range of `dt` (7.2, decision 9) | 13 |

---

## 5. Probes

Tool: `brief-11/tools/probe_data.py`. **Only the owner runs it.** It reads `brief-12/probe.yaml` to
`brief-15/probe.yaml` and its own list, merges equal calls, prints every call that is not read-only or that
costs money, and waits for a yes before those.

### 5.1 One key set

The four files already use the same keys: `id`, `service` (the boto3 client), `operation`, `parameters`,
`read_only`, `costs`, `decides`. Keep them. Additions, all optional:

| Key | Meaning | Why |
|---|---|---|
| `when` | `start` (default), `after 11-lake`, `after 12-ingest`, `after 14-serve` | Brief 15 uses it for the calls that need a deployed stack. |
| `region` | default `eu-north-1` | The plan state is read in `us-east-1`. |
| `pass` | one sentence: what a good answer looks like | The tool prints it next to the result. |
| `expect` | only in `brief-11/probe.yaml`: a check the tool makes on the saved facts | What may be saved is a list in `brief-11/tools/probe_calls.py`, not in these files; see 5.6. |

### 5.2 Read calls, first run

All free. "Read today" is what the read-only profile got on 2026-12-23.

| ID | Service, operation | Parameters | Pass | Read today | Needed by |
|---|---|---|---|---|---|
| R1 | `freetier` GetAccountPlanState | none; `us-east-1` | active, end date in the future | Free, ACTIVE, 2027-05-09 | all |
| R2 | `athena` ListEngineVersions | none | contains `Athena engine version 3` | yes | 11 |
| R3 | `athena` ListWorkGroups | none | no `rl-data-*` before the first apply | only `primary` | 11, 12, 14 |
| R4 | `athena` GetWorkGroup | `WorkGroup: primary` | effective engine version 3 | yes | 12, 14 |
| R5 | `service-quotas` ListServiceQuotas | `ServiceCode: athena` | active DML queries at least 20 | 20 | 11, 12 |
| R6 | `glue` GetDatabases | none | no `rl_*` before the first apply | none | 11, 14 |
| R7 | `s3` HeadBucket | the state bucket, name built at run time | 200 | exists | 11 |
| R8 | `iam` ListOpenIDConnectProviders | none | one ends with `token.actions.githubusercontent.com` | see lab settings | 11 |
| R9 | `stepfunctions` ListStateMachines | `maxResults: 10`, all pages | answers; no `rl-data-*` | answers, none | 11, 12, 15 |
| R10 | `stepfunctions` ValidateStateMachineDefinition | `{"StartAt": "Done", "States": {"Done": {"Type": "Succeed"}}}`, `type: STANDARD` | `result` is `OK` | not called | 11, 12 |
| R11 | `scheduler` ListSchedules | `MaxResults: 10` | answers | answers, empty | 11, 12 |
| R12 | `events` ListRules | `NamePrefix: rl-data-` | answers, empty | empty | 12 |
| R13 | `lambda` GetAccountSettings | none | concurrent executions at least 50 | 400 | 12 |
| R14 | `dynamodb` ListTables | none | no `rl-data-*` | none | 12, 14 |
| R15 | `ssm` DescribeParameters | `Name` `BeginsWith` `/rl/data/` | empty before the first apply | not verified | 13, 14 |
| R16 | `bedrock-agentcore-control` ListGateways | `maxResults: 10` | answers; no `rl-data-tools` | answers | 14, 15 (critical) |
| R17 | `bedrock-agentcore-control` ListPolicyEngines | `maxResults: 10` | answers; no `rl_data_tools` | answers | 14, 15 (critical) |
| R18 | `bedrock` GetFoundationModel | `modelIdentifier: amazon.nova-lite-v1:0` | `ON_DEMAND`, `ACTIVE` | yes | 14, 15 |
| R19 | `s3vectors` ListVectorBuckets | `maxResults: 10` | answers | answers, empty | 13 (critical) |
| R20 | `bedrock-agent` ListKnowledgeBases | `maxResults: 10` | nothing depends on it | answers, empty | 13 |

A list call that answers proves the service is reachable. It does not prove that the plan or the SCP allows
a **create**.

### 5.3 Read calls after an apply (Brief 15)

| ID | Service, operation | Parameters | When | Pass |
|---|---|---|---|---|
| R21 | `glue` GetTable | `rl_raw`, `events` | after `11-lake` | column `payload`, `projection.enabled` is `true` |
| R22 | `glue` GetTable | `rl_stg`, `stg_events` | after the first dbt build | column `batch_id`, location under `tables/rl_stg/stg_events/` |
| R23 | `glue` GetTables | `rl_ops` | after the migrations of Brief 12 | the tables and view of section 4.3 |
| R24 | `athena` GetWorkGroup | `rl-data-agent` | after `14-serve` | managed results on, engine version 3, scan limit set |
| R25 | `ssm` GetParameter | `/rl/data/agent/enabled` | after `14-serve` | `true` or `false` |
| R26 | `dynamodb` DescribeTable | `rl-data-agent-budget` | after `14-serve` | key `pk` |

### 5.4 Calls that run a model (not read-only, billed)

| ID | Service, operation | Parameters | Pass | Cost | Needed by |
|---|---|---|---|---|---|
| M1 | `bedrock-runtime` Converse | `amazon.nova-lite-v1:0`, one user message "Answer with the word ok.", `maxTokens: 5`, `temperature: 0` | an answer and `usage` | a few tokens | 14, 15 |
| M2 | `bedrock-runtime` InvokeModel | `amazon.titan-embed-text-v2:0`, body `{"inputText": "backup timer stopped", "dimensions": 512, "normalize": true}` | 512 numbers and `inputTextTokenCount` | a few tokens | 13 |

### 5.5 Create-and-delete tests

Needed first by Brief 11 (step 0 of its assignment); C6 to C10 also decide things for Briefs 12, 14 and 15.
Together under 0.01 USD: about 25 billed queries at 0.00005 USD, one query stopped by the scan limit, and a
few dozen S3 requests.

**Rules that leave nothing behind**

1. Fixed names, so a later run finds what an earlier one left. Everything carries the mark
   `ManagedBy = probe` (tag, or a parameter on the Glue database).
2. C0 looks for the fixed names first. Something with the mark is removed before the test starts. Something
   without the mark stops the probe: it is not ours. One exception: an empty probe bucket without a tag,
   left by a stop between the create and the tagging.
3. The clean-up step is registered **before** the create call, because a create can succeed and still
   return an error. Clean-up of something that does not exist counts as success.
4. Clean-up runs in `finally`, in reverse order. A failed step is recorded and the next one still runs.
5. The last step reads every fixed name again. If anything is left, the tool prints it and exits with an
   error.
6. The first failure of Glue, Athena or Iceberg (C2, C3, C5, C8) stops the tests, starts the clean-up and
   prints the exact masked error, as the assignment asks. The other tests record a failure and go on.

**Steps**

| ID | Call | Parameters | Pass | Clean-up registered before it | Needed by |
|---|---|---|---|---|---|
| C0 | HeadBucket, GetWorkGroup, GetDatabase | the fixed names | not found | none | 11 |
| C1 | `s3` CreateBucket, PutPublicAccessBlock, PutBucketTagging | `rl-data-probe-<account>-eu-north-1`, **no versioning** | 200 | D6 | 11 |
| C2 | `athena` CreateWorkGroup | `rl-data-probe`; enforced; `OutputLocation` `s3://<probe>/results/`; `Athena engine version 3`; `BytesScannedCutoffPerQuery` 10000000 | GetWorkGroup shows the same values | D5 | 11 |
| C3 | `glue` CreateDatabase | `rl_probe` | GetDatabase answers | D3 | 11 |
| C4 | `s3` PutObject, twice | `IfNoneMatch: "*"`, key `incoming/source=probe_a/dt=<today>/batch=<batch_id>/events.ndjson`, the lines below | first 200, second refused (412 expected) | D6 covers it | 11, 12 |
| C5 | Athena DDL | external table `rl_probe.events_openx` | SUCCEEDED, 0 bytes scanned | D2 | 11 |
| C6 | Athena SELECT | nested payload, see below | the scalar values come back | none | 11, 12, 15 |
| C7 | Athena SELECT | the same with `source = 'probe_x'`, not in the enum | 0 rows and **no error** | none | 11, 12 |
| C8 | Athena CTAS | Iceberg table `rl_probe.iceberg_events` with `location` in the enforced workgroup | SUCCEEDED; the location is under `tables/`, not `results/` | D1 | 11 |
| C9 | Athena MERGE, twice, then `"iceberg_events$snapshots"` | new rows first, then the same statement again | second MERGE changes 0 rows; record the snapshot count before and after | none | 12 |
| C10 | Athena SELECT | `FOR VERSION AS OF <first snapshot>`; `ExecutionParameters: ["'p1'"]` with `WHERE event_id = ?` | old row count; one row | none | 12, 14 |
| C11 | Athena OPTIMIZE, then VACUUM | `rl_probe.iceberg_events` | both SUCCEEDED | none | 11 |
| C12 | `s3` PutObject, DDL, SELECT | 30 MB of plain NDJSON under `big/`, table `rl_probe.events_big` | CANCELLED; save the masked `StateChangeReason` and the bytes scanned | D2 | 11, 14 |
| C13 | `athena` CreateWorkGroup, SELECT, GetQueryResults | `rl-data-probe-managed` with `ManagedQueryResultsConfiguration` enabled and no `OutputLocation` | one row through GetQueryResults | D4 | 14, 15 |
| C14 | `scheduler` CreateScheduleGroup | `rl-data-probe` | created: the plan allows writes to Scheduler without needing a role | D7 | 11, 12 |

**Clean-up, in the order it runs**

| ID | Call | Checked by |
|---|---|---|
| D7 | `scheduler` DeleteScheduleGroup `rl-data-probe` | GetScheduleGroup until not found; the state is `DELETING` for a while |
| D4 | `athena` DeleteWorkGroup `rl-data-probe-managed`, `RecursiveDeleteOption: true` | not found |
| D1 | Athena `DROP TABLE IF EXISTS rl_probe.iceberg_events`, which also removes the data ([DROP TABLE](https://docs.aws.amazon.com/athena/latest/ug/querying-iceberg-drop-table.html)) | `glue` GetTable: not found. If Athena fails: `glue` DeleteTable, and D6 removes the files |
| D2 | `glue` DeleteTable for `events_openx`, `events_hive`, `events_big` | not found |
| D3 | `glue` DeleteDatabase `rl_probe` | not found |
| D5 | `athena` DeleteWorkGroup `rl-data-probe`, `RecursiveDeleteOption: true` (after D1, which needs it) | not found |
| D6 | `s3`: abort open multipart uploads, DeleteObjects for all keys, DeleteBucket | HeadBucket: 404 |

Before D1 the tool stops queries that still run (StopQueryExecution), so none writes after the bucket is
empty.

**The nested-payload question (C5, C6)**

Four lines in the object; field order, spaces and values are chosen on purpose:

```json
{"event_id":"p1","event_type":"probe","occurred_at":"2026-12-23T10:00:00Z","payload":{"b_key":1,"a_key":"x","price":1.50,"nested": {"k": [1, 2, {"z": null}]},"text":"žluť","Upper":"U"}}
{"event_id":"p2","event_type":"probe","occurred_at":"2026-12-23T10:00:01Z","payload":[1,{"a":"b"}]}
{"event_id":"p3","event_type":"probe","occurred_at":"2026-12-23T10:00:02Z","payload":null}
{"event_id":"p4","event_type":"probe","occurred_at":"2026-12-23T10:00:03Z"}
```

```sql
CREATE EXTERNAL TABLE rl_probe.events_openx (
  event_id string, event_type string, occurred_at string, payload string
)
PARTITIONED BY (source string, dt string)
ROW FORMAT SERDE 'org.openx.data.jsonserde.JsonSerDe'
LOCATION 's3://<probe>/incoming/'
TBLPROPERTIES (
  'projection.enabled' = 'true',
  'projection.source.type' = 'enum',
  'projection.source.values' = 'probe_a,probe_b',
  'projection.dt.type' = 'date',
  'projection.dt.format' = 'yyyy-MM-dd',
  'projection.dt.range' = '<today>,NOW+1DAYS'
);

SELECT event_id, payload,
       json_extract_scalar(payload, '$.b_key')       AS b_key,
       json_extract_scalar(payload, '$.nested.k[0]') AS nested_k0,
       json_extract_scalar(payload, '$.text')        AS text_value,
       "$path" LIKE '%/batch=<batch_id>/%'           AS path_ok
FROM rl_probe.events_openx
WHERE source = 'probe_a' AND dt = '<today>'
ORDER BY event_id;
```

| Result | Meaning |
|---|---|
| `p1` gives `1`, `1`, `žluť`, and `path_ok` is true | **Pass.** `payload string` is the shape of `rl_raw.events`. |
| `payload` is NULL, is not JSON (for example `{b_key=1, ...}`), or the query fails | Repeat with table `events_hive` and `org.apache.hive.hcatalog.data.JsonSerDe`. |
| both fail | Fallback of the Brief 11 plan: one text column with the whole line; `stg_events` and the checks of Brief 12 take the envelope apart. |

Record as yes or no, because no document answers it: is the parsed `payload` equal to the input; is the key
order kept; are the spaces kept; is `1.50` still `1.50`; is `Upper` still upper case; do `p3` and `p4` both
give NULL.

### 5.6 What the evidence file may contain

File: `brief-11/docs/evidence/probe-<date>.json`, committed by hand after a look. The tool writes only
fields from an allow-list, never a whole response.

| May be saved | Never saved |
|---|---|
| call ID, service, operation, brief, start time in UTC, duration | the answer of `sts:GetCallerIdentity`, any ARN |
| `ok`, or the error code and the masked message | request IDs, host IDs, access key IDs, the name of the profile |
| counts ("2 gateways"), and names only if they start with `rl-data-`, `rl_data_`, `rl_probe` or `/rl/data/` | names of other projects' resources, bucket names with the account ID |
| plan type, status, end date | the credit balance |
| engine version, quota value, query state, bytes scanned, snapshot count, the yes and no answers of C6 | S3 paths, the text a model returned, embedding values |
| the result of each clean-up step | |

Two safety nets before the file is written: every run of 12 digits becomes `<account>`, and a final scan
refuses to write the file if it still finds 12 digits, an access key ID (`AKIA`, `ASIA`), an ARN with an
account, or an e-mail address. A test feeds the tool a made-up response with the account `111122223333` and
expects the refusal.

### 5.7 What the probe cannot answer

- `scheduler:CreateSchedule`, `bedrock-agentcore-control:CreateGateway` and `CreateGatewayTarget` need a
  role that only the bootstrap creates. The first apply of Briefs 12 and 14 shows them.
- Whether dbt-athena 1.11.3 works under dbt-core 1.12.8. That is `dbt debug` and the first build (A4, A7).

---

## 6. Account facts

Read 2026-12-23 with `freetier:GetAccountPlanState` (endpoint in `us-east-1`):

| Field | Value |
|---|---|
| Plan | Free |
| Status | ACTIVE |
| End date | **2027-05-09** |

- After the end date, or earlier when the credits run out, the account closes. AWS keeps the content for 90
  days; upgrading to a paid plan within that time keeps the account
  ([Free plan](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html)).
- The credit balance is not written here, because the repository is public. The probe reads the plan state
  again on every run and stores only the type, status and end date.
- Everything that must outlive the account (results, evidence, query output) has to be in Git before the end
  date.
- AWS lists Athena, Glue, S3, Lambda, Step Functions, EventBridge, DynamoDB, Bedrock and Bedrock AgentCore
  among the services for new accounts, without cross-Region features
  ([supported services](https://docs.aws.amazon.com/accounts/latest/reference/supported-services-sign-up-new.html)).
  The [Free Tier page](https://aws.amazon.com/free/) also shows the label "Paid plan exclusive" near
  AgentCore. This account already has a gateway in state READY and an ACTIVE policy engine, created
  2026-12-15 and 2026-12-17 `[account]`.

---

## 7. Open points

### 7.1 Not verified

| # | What | How it gets answered |
|---|---|---|
| 1 | dbt-athena 1.11.3 running under dbt-core 1.12.8. They install together and import (1.2); no project was parsed or built with the target `athena`. | `dbt debug` and `dbt parse` in A4, first build in A7 |
| 2 | The exact text of a nested object in a `string` column, and whether nested upper-case keys survive. | C6 |
| 3 | Whether a `MERGE` that changes nothing still creates a snapshot. | C9 |
| 4 | Whether the 100-partition limit counts for `MERGE` exactly as for `INSERT INTO`. The documentation does not say. | the first large merge; keep below 100 until then |
| 5 | Creating a schedule on the Free plan. Only list calls were made. | C14, then the first apply of Brief 12 |
| 6 | Creating a new AgentCore gateway and target now. The existing gateway only shows that it worked on 2026-12-15. | first apply of Brief 14 |
| 7 | Whether the account may run Nova Lite and Titan V2. Both are offered on demand and ACTIVE in `eu-north-1` `[account]`. | M1, M2 |
| 8 | Managed query results in `eu-north-1`. | C13 |
| 9 | The error code of a refused conditional write (412 expected), and the behaviour when the current version is a delete marker. | C4; the delete marker is not tested |
| 10 | Prices of Nova Lite, DynamoDB, Lambda and AgentCore. Brief 13 read these for `eu-north-1` from the AWS price list in December 2026: Titan V2 0.021 USD per million tokens (batch 0.0105); S3 Vectors 0.06 USD per GB-month, 0.20 USD per GB written, 2.50 USD per million queries, 0.055 USD per thousand other requests. | Price List API, before Brief 14 estimates costs |
| 11 | "dbt version 2 has no Athena adapter" (assignment). | not needed while 1.12 is pinned |
| 12 | That no parameter under `/rl/data/` exists. The OIDC provider is taken from the lab settings, and the missing roles from section 1 of the Brief 11 plan. | R8, R15 |

### 7.2 Decisions of the owner

All recommendations below were approved on 2026-12-23. The probe (10) is run by the owner.

| # | Question | Decision |
|---|---|---|
| 1 | Approve the pins of section 1.1, with dbt-athena 1.11.3 under dbt-core 1.12.8. | **Yes.** If A4 shows a fault, go back to dbt-core 1.11, as the Brief 11 plan says. |
| 2 | dbt-core 1.12 downloads one program from GitHub during the install. | **Accept it.** The hash of the archive covers the download. Cache it in CI, and install a pinned `packaging` first with `--no-build-isolation`, so that nothing comes without a hash. |
| 3 | `rl-data-ci-apply` does not fit into 10,240 characters: Briefs 12 and 14 alone take 8,605 (`brief-11/PLAN.md`, 11.4). | **Allow a deviation from the lab settings** for `rl-data-ci-apply` and `rl-data-ci-plan`: the base with every Deny stays inline, each brief's part becomes its own managed policy with a golden file and exclusive attachment. |
| 4 | Approve the names of section 4, including the new ones: role `rl-data-events-care`, state machine `rl-data-table-care`, source `synthetic_volume`, and the `probe` names. | **Yes, as a whole.** A name changed later costs a new apply in several stacks. |
| 5 | One list of `source` values. Brief 12 writes `drill_results` and `eval_results` where Brief 11 uses one value per source brief. | **Keep Brief 11's values** plus `synthetic_drills` and `data_drill_results`. A wrong value returns no rows and no error, so the upload tools must refuse one that is not in `sources.yaml`. |
| 6 | Table care against time travel: with the defaults, `VACUUM` ends access to snapshots older than 5 days. | **Run table care only on `rl_core`**, as B12 plans. Leave `rl_stg`, `rl_ops` and `rl_serve` out until the recovery drill of Brief 12 and the evaluation of Brief 14 are done. |
| 7 | dbt project settings: `+table_type: iceberg`, `s3_data_naming: schema_table_unique`. | **Fix both** and test them on the manifest in CI. |
| 8 | Shape of `rl_raw.events`. | **OpenX SerDe with `payload string`**, lower-case keys on every level. Fallback after a failed C6: one text column. |
| 9 | Range of `dt` in the projection. | **First real day to `NOW+1DAYS`**, `dt` in UTC. The first day comes from the pinned commits. The up to 60 days of `synthetic_volume` must lie inside the range as well, or its rows are invisible without an error: the range starts at the earlier of the two days. |
| 10 | The probe creates and deletes a bucket, two workgroups, a Glue database, tables and a schedule group, and makes two model calls. Calculated cost under 0.01 USD without the model calls. | **Allow it**, run by the owner, with the rules of 5.5. |
| 11 | The Free plan ends 2027-05-09. | **Do all live runs before it** and decide about an upgrade by 2027-04-09, one month earlier. |
