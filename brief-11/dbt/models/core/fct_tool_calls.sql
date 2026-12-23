{#
  One row per tool the model asked for. A count of executed calls leaves out status = 'not_executed': that is the
  agent's own report, or a tool it was never offered. The only core table that grows with the synthetic volume.
#}
{{ config(partitioned_by=xdb_partitions(['day(occurred_at)'])) }}

select *
from {{ ref('stg_tool_calls') }}
