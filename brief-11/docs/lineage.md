# Lineage

What every model of the dbt project reads. Written by `python -m tools.lineage` from the manifest of a build; do not edit.
`tests/test_dbt_build.py` fails when this page is out of date.

```mermaid
flowchart LR
  case_map["case_map"]
  dim_config["dim_config"]
  dim_task["dim_task"]
  fct_agent_runs["fct_agent_runs"]
  fct_drill_runs["fct_drill_runs"]
  fct_eval_results["fct_eval_results"]
  fct_tool_calls["fct_tool_calls"]
  mart_drill_slo["mart_drill_slo"]
  mart_gate_summary["mart_gate_summary"]
  mart_ingest_lag["mart_ingest_lag"]
  mart_kb_releases["mart_kb_releases"]
  ops_releases["ops_releases"]
  rl_ops_ops_batches["rl_ops.ops_batches"]
  rl_ops_ops_dq_results["rl_ops.ops_dq_results"]
  rl_raw_events["rl_raw.events"]
  srv_data_drills["srv_data_drills"]
  srv_drill_runs["srv_drill_runs"]
  srv_gate_summary["srv_gate_summary"]
  srv_ingest_lag["srv_ingest_lag"]
  srv_tool_calls["srv_tool_calls"]
  stg_agent_runs["stg_agent_runs"]
  stg_data_drill_runs["stg_data_drill_runs"]
  stg_drill_runs["stg_drill_runs"]
  stg_eval_results["stg_eval_results"]
  stg_events["stg_events"]
  stg_kb_chunks["stg_kb_chunks"]
  stg_tool_calls["stg_tool_calls"]
  fct_eval_results --> dim_config
  case_map --> dim_task
  fct_eval_results --> dim_task
  case_map --> fct_agent_runs
  stg_agent_runs --> fct_agent_runs
  stg_drill_runs --> fct_drill_runs
  stg_eval_results --> fct_eval_results
  stg_tool_calls --> fct_tool_calls
  fct_drill_runs --> mart_drill_slo
  fct_eval_results --> mart_gate_summary
  rl_ops_ops_batches --> mart_ingest_lag
  stg_kb_chunks --> mart_kb_releases
  stg_data_drill_runs --> srv_data_drills
  fct_drill_runs --> srv_drill_runs
  fct_eval_results --> srv_gate_summary
  mart_gate_summary --> srv_gate_summary
  rl_ops_ops_batches --> srv_ingest_lag
  rl_ops_ops_dq_results --> srv_ingest_lag
  fct_tool_calls --> srv_tool_calls
  stg_events --> stg_agent_runs
  stg_events --> stg_data_drill_runs
  stg_events --> stg_drill_runs
  stg_events --> stg_eval_results
  rl_raw_events --> stg_events
  stg_events --> stg_kb_chunks
  stg_events --> stg_tool_calls
```

| Name | Layer | Reads |
|---|---|---|
| `dim_config` | core | `fct_eval_results` |
| `dim_task` | core | `case_map`, `fct_eval_results` |
| `fct_agent_runs` | core | `case_map`, `stg_agent_runs` |
| `fct_drill_runs` | core | `stg_drill_runs` |
| `fct_eval_results` | core | `stg_eval_results` |
| `fct_tool_calls` | core | `stg_tool_calls` |
| `mart_drill_slo` | marts | `fct_drill_runs` |
| `mart_gate_summary` | marts | `fct_eval_results` |
| `mart_ingest_lag` | marts | `rl_ops.ops_batches` |
| `mart_kb_releases` | marts | `stg_kb_chunks` |
| `ops_releases` | ops | - |
| `case_map` | seed | - |
| `srv_data_drills` | serve | `stg_data_drill_runs` |
| `srv_drill_runs` | serve | `fct_drill_runs` |
| `srv_gate_summary` | serve | `fct_eval_results`, `mart_gate_summary` |
| `srv_ingest_lag` | serve | `rl_ops.ops_batches`, `rl_ops.ops_dq_results` |
| `srv_tool_calls` | serve | `fct_tool_calls` |
| `rl_ops.ops_batches` | source | - |
| `rl_ops.ops_dq_results` | source | - |
| `rl_raw.events` | source | - |
| `stg_agent_runs` | staging | `stg_events` |
| `stg_data_drill_runs` | staging | `stg_events` |
| `stg_drill_runs` | staging | `stg_events` |
| `stg_eval_results` | staging | `stg_events` |
| `stg_events` | staging | `rl_raw.events` |
| `stg_kb_chunks` | staging | `stg_events` |
| `stg_tool_calls` | staging | `stg_events` |
