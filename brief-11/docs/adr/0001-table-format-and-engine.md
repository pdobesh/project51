# 0001: Table format and engine

- Status: **accepted** by the owner on 2026-12-24
- Date: 2026-12-23
- Decides: the owner

Every fact below names the section of [`reference-data-stack.md`](../../../reference-data-stack.md) that holds it with its source. What is marked
*choice* is a judgement and has no source. Nothing here was measured yet; B11 measures cost and run time.

## Context

The lab's results are a few hundred events today and about a million generated ones in B11. They have to be merged by
`event_id`, read by Athena, tested without AWS, and deleted without a rest. The account may use only `eu-north-1`.

## Decision

1. **Apache Iceberg version 2 tables in our own S3 bucket, with the AWS Glue Data Catalog.** dbt creates them, Terraform
   creates the databases and buckets.
2. **Amazon Athena engine version 3**, set explicitly in every workgroup.
3. **dbt-core 1.12.8 with dbt-athena 1.11.3 and dbt-duckdb 1.12.0**, all pinned. DuckDB runs the same models offline.

## Why

| Claim | Source |
|---|---|
| Athena creates and works on Iceberg version 2 only, so version 3 is no option. | 2.1 |
| Athena reads Iceberg tables only through the Glue Data Catalog. | 2.1 |
| On Iceberg, dbt-athena has the strategies `append`, `merge` and `microbatch`. `merge` with a `unique_key` makes a second load harmless. | 2.3 |
| Iceberg keeps snapshots and Athena shows them as metadata tables. Briefs 12 and 14 use them for recovery and for a pinned release. | 2.1, 2.4 |
| An Iceberg table keeps its own location in a workgroup with an enforced result location. A Hive table would go to the results bucket, which deletes after 7 days. | 2.3 |
| Engine `AUTO` leaves the version to AWS, therefore an explicit version 3. | 2.1 |
| The DuckDB engine of Athena is a preview and is not offered in `eu-north-1`. | 2.1 |
| dbt-athena has no release 1.12. Version 1.11.3 allows dbt-core below 2.0, so both adapters share dbt-core 1.12.8; `pip check` finds no conflict. | 1.1, 1.2 |

**dbt creates the tables, not Terraform** (`BRIEF.md`, step 6). dbt drops and renames them while it builds (2.3), and a table's path
ends with a new random ID each time (2.3). Terraform would see that as drift after every build.

## Alternatives

| Alternative | Why not |
|---|---|
| S3 Tables as the main path | *Choice.* The assignment asks for plain Iceberg and keeps S3 Tables as an optional comparison (`BRIEF.md`, OPTIONAL). With our own bucket the table care, the prefixes in the IAM policies and the clean-up stay visible. dbt-athena 1.11.3 has code for S3 Tables, which we did not try. The reference has no section on S3 Tables, so this ADR claims nothing about their price or limits. |
| Hive tables with Parquet | The adapter's default. No `merge` for them here, and with our workgroups they land in the results bucket (2.3). |
| dbt version 2 | The assignment says that it has no Athena adapter (`BRIEF.md`, known pitfalls); dbt-athena 1.11.3 requires dbt-core below 2.0 (1.2). |
| Fall back to dbt-core 1.11 | Kept as the way out if 1.12.8 and dbt-athena 1.11.3 do not run together (`PLAN.md`, R4). |

## Consequences

- `+table_type: iceberg` stands for the whole project, and a test checks the manifest (2.3, rule 1).
- Policies and other briefs use the prefix `tables/<database>/<table>/`, never a full path (2.3, rule 2).
- Small files and old snapshots stay until `OPTIMIZE` and `VACUUM` run. `VACUUM` with its defaults removes snapshots older than 5 days (2.4), so
  it runs on `rl_core` only.
- One write covers at most 100 partitions (2.1). The adapter writes more in batches (2.3); B11 loads windows of at most 60 days.
- Every query is billed for at least 10 MB (2.1). At our size the number of queries sets the cost, not the data.
- DuckDB is not Athena. The offline tier proves the logic of the models and the syntax of the Athena SQL. Types and results on Athena are
  proved only by a build there and by `tools/parity.py`.

## Not verified

- dbt-athena 1.11.3 under dbt-core 1.12.8 against Athena: `dbt parse`, `dbt debug` and a build (1.2).
- Parity of the two engines, and every cost and run time.
