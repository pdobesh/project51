{#
  One row per run of a data incident drill (Brief 14). Left out: aborted runs, which have no verdict, and the
  class bad_publish, which publishes bad rows on purpose to practise the correction.
#}
{{ config(materialized='table', partitioned_by=serve_partitions(['day(run_date)'])) }}

select
    cast(occurred_at as date) as run_date,
    drill_class as fault_class,
    stage_as_expected as caught_at_expected_stage,
    detection_seconds,
    bad_rows_published,
    label_correct as rule_label_correct
from {{ ref('stg_data_drill_runs') }}
where not synthetic
  and final_status <> 'aborted'
  and drill_class <> 'bad_publish'
