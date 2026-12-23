-- Macros that make the check files run unchanged on DuckDB. The files are written in Athena
-- engine version 3 (Trino) SQL; these give DuckDB the Trino names. Loaded by ops/duckdb_harness.py
-- before any check runs. Never deployed.
--
-- Shared, needs no macro: json_extract (JSON, SQL NULL when the key is missing), TRY_CAST,
-- count_if, date_diff('second', a, b), abs, greatest, coalesce, approx-free aggregates,
-- "$path" as a quoted column name, UNION ALL, VALUES ... AS f(c).

CREATE OR REPLACE MACRO json_extract_scalar(j, p) AS json_extract_string(j, p);
CREATE OR REPLACE MACRO approx_percentile(x, p) AS quantile_cont(x, p);
CREATE OR REPLACE MACRO from_iso8601_timestamp(s) AS CAST(s AS TIMESTAMPTZ);
CREATE OR REPLACE MACRO array_join(l, sep) AS array_to_string(l, sep);
