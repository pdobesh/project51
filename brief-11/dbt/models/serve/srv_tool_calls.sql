{#
  One row per tool call an agent run executed (Brief 14): the one large table, and the only one with synthetic
  rows. Partitioned by `synthetic` first, so a metric over real calls never scans the generated ones.
  not_executed is the agent's own report or a tool it was never offered. duration_ms is a double and null in
  every real row, because no source records it (data-interfaces-v1.md, I14).
#}
{{ config(materialized='table', tags=['volume'], partitioned_by=serve_partitions(['synthetic', 'day(call_date)'])) }}

select
    cast(occurred_at as date) as call_date,
    gen_ai_tool_name as tool,
    cast(duration_ms as double) as duration_ms,
    synthetic
from {{ ref('fct_tool_calls') }}
where status <> 'not_executed'
