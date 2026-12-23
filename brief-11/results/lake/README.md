# Results from the live lake

Measured on AWS by the tools below, run by the owner from `brief-11/`. **Nobody edits these files.** A wrong or old
result is measured again. A file that is not here was not measured yet; that is not a zero.

| File | What it is | Command |
|---|---|---|
| `mart_gate_summary.json` | every row of `rl_mart.mart_gate_summary` | `python -m tools.measure mart --profile <profile> --mart mart_gate_summary` |
| `mart_drill_slo.json` | every row of `rl_mart.mart_drill_slo` | `python -m tools.measure mart --profile <profile> --mart mart_drill_slo` |
| `build-1x.json` | the queries of one `dbt build` without the synthetic volume | `python -m tools.measure build --profile <profile> --since <time> --until <time> --volume 1x` |
| `build-100x.json` | the same with the set of `tools/make_volume.py` loaded | the same with `--volume 100x` |
| `scan-limit.json` | what the scan limit of `rl-data-ci` did to a query without a partition filter | `python -m tools.measure limit --profile <profile>` |
| `scoreboard.json` | the mart compared with the scoreboard of Brief 10 | `python -m tools.scoreboard --evals <folder> --mart results/lake/mart_gate_summary.json` |
| `parity.md` | the same tables built on DuckDB and on Athena, compared; it does not hold its own time or commit | `python tools/parity.py --number 0 --profile <profile> --output results/lake/parity.md` |

A new run of `tools.measure` keeps the earlier file as `<name>-<time of that measurement>.json`, also a failed one.

## How to read them

- Every file has `schema_version`, `tool`, `kind`, `measured_at` (UTC) and `commit`. In the files of `tools.measure`,
  `uncommitted_changes` is true when `dbt/`, `infra/` or `tools/` differed from that commit.
- **Mart:** `rows` is a list of objects, column name to value. Every value is the text Athena returned, also numbers and
  booleans (`"true"`), so nothing is rounded; `null` is null. `columns` has the types. Rows with `synthetic` `"true"`
  come from generated data: never add them to the others. `count_real` and `count_synthetic` count the two kinds.
- **Build:** every query submitted from `since` up to, but not including, `until`. Athena does not say who sent a query,
  so nothing else may run in `rl-data-etl` in that window, not even `measure mart` or the table care. The label `1x` or
  `100x` is what the owner said; the tool cannot check it. `wall_seconds` goes from the first submission to the last end
  of a query, without the start of dbt. `engine_seconds` is a sum, and queries run side by side, so it can be larger.
  `largest_scan` is the one query of the window that scanned most: `bytes`, `state` and `statement_type`, without its
  SQL; `null` when no query has a known size. `scan_limit_bytes` is the limit per query of `rl-data-etl` when the tool
  ran, `null` when none is set. Compare these two: the limit holds for one query, not for the sum in `bytes_scanned`.
- **Scan limit:** only `cancelled_by_limit` `true` is a success. `outcome` `"not cancelled"` means that the query read
  everything below the limit: the data was too small, and nothing is proven.
- **`usd`** is calculated, not read from a bill: 5 USD per TB, rounded up to the next MB, at least 10 MB per query. A
  cancelled query is billed, a failed one and DDL are free.
