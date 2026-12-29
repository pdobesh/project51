| Table | Rows DuckDB | Rows Athena | SHA-256 DuckDB | SHA-256 Athena | Equal |
|---|---|---|---|---|---|
| `case_map` | 20 | 20 | `feeb2ae2addaa10f` | `feeb2ae2addaa10f` | yes |
| `dim_config` | 4 | 4 | `2eb9e4bc33e1da90` | `2eb9e4bc33e1da90` | yes |
| `dim_task` | 26 | 26 | `b1bf05d37bfa03bc` | `b1bf05d37bfa03bc` | yes |
| `fct_agent_runs` | 91 | 91 | `0344dd199cb11c65` | `0344dd199cb11c65` | yes |
| `fct_drill_runs` | 19 | 19 | `c3c0f0325214e91c` | `c3c0f0325214e91c` | yes |
| `fct_eval_results` | 126 | 126 | `fd5001abe41237bc` | `fd5001abe41237bc` | yes |
| `fct_tool_calls` | 304 | 304 | `d5dc7798ffde3832` | `d5dc7798ffde3832` | yes |
| `mart_drill_slo` | 6 | 6 | `97b0bc2f89577114` | `97b0bc2f89577114` | yes |
| `mart_gate_summary` | 12 | 12 | `8016cb8cc9b4b3d6` | `8016cb8cc9b4b3d6` | yes |
| `mart_ingest_lag` | 3 | 3 | `b54788de660ade1b` | `b54788de660ade1b` | yes |
| `mart_kb_releases` | 0 | 0 | `33e64146c544e324` | `33e64146c544e324` | yes |

11 of 11 tables are equal. The hashes are cut to 16 characters; the comparison uses all 64.
