{#
  One row per tool call an agent run executed (Brief 14): the one large table, and the only one with synthetic
  rows. Partitioned by `synthetic` first, so a metric over real calls never scans the generated ones.
  not_executed is the agent's own report or a tool it was never offered. duration_ms is a double and null in
  every real row, because no source records it (data-interfaces-v1.md, I14).

  Each synthetic call is here 27 times, a real one once. The volume of tools/make_volume.py has about 749,000 executed
  calls, so that makes about 20 million rows: a query over all of duration_ms has to pass the scan limit of 100 MB of
  the workgroup rl-data-agent (owner's decision of 2026-12-24, brief-14/PLAN.md, section 12). Copy 1 keeps its duration.
  The others get it times 0.75 to 1.25, computed from the time of the call and the number of the copy, because equal
  values would be compressed away. No random(): every build gives the same rows.
#}
{%- set copies = var('synthetic_call_copies', 27) | int %}
{{ config(materialized='table', tags=['volume'], partitioned_by=serve_partitions(['synthetic', 'month(call_date)'])) }}

with copies as (
    select n
    from (values {% for n in range(1, copies + 1) %}({{ n }}){{ ', ' if not loop.last }}{% endfor %}) as v (n)
)

select
    cast(c.occurred_at as date) as call_date,
    c.gen_ai_tool_name as tool,
    case
        when copies.n = 1 then cast(c.duration_ms as double)
        else cast(c.duration_ms as double) * (
            0.75e0 + 0.5e0 * mod(
                (date_diff('second', {{ xdb_timestamp('cast(c.occurred_at as date)') }}, c.occurred_at) + 1) * copies.n * 0.6180339887498949e0,
                1e0
            )
        )
    end as duration_ms,
    c.synthetic
from {{ ref('fct_tool_calls') }} c
join copies on copies.n = 1 or c.synthetic
where c.status <> 'not_executed'
