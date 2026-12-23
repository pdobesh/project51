{#
  One row per real run of a platform drill (Brief 14). drill_case splits restore-db by fresh_node: the two cases
  have other limits, and one median over both describes neither (data-interfaces-v1.md, I21).
#}
{{ config(materialized='table', partitioned_by=serve_partitions(['day(run_date)'])) }}

select
    cast(occurred_at as date) as run_date,
    drill,
    case
        when fresh_node then drill || '-fresh-node'
        when not fresh_node then drill || '-running-node'
        else drill
    end as drill_case,
    cast(detection_seconds as double) as detection_seconds,
    cast(recovery_seconds as double) as recovery_seconds,
    cast(detection_limit_seconds as bigint) as detection_limit_seconds,
    detection_within_limit
from {{ ref('fct_drill_runs') }}
where not synthetic
