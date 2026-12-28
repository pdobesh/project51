{#
  One row per source, drill and fresh_node (data-interfaces-v1.md, 8.2). Do not compare recovery between drills: it
  starts at the moment named in recovery_from. Real and generated runs are never in one row: see `synthetic`.

  The median is exact: the middle value, or the mean of the two middle ones. Of n values sorted from 1, those are the
  places with |2 * place - n - 1| <= 1. Athena has no exact median, and this form is the same SQL on both engines.
  The medians and shares are counted per group of this table, not over all drills.
#}
with runs as (
    select
        *,
        row_number() over (partition by source, drill, fresh_node, synthetic order by detection_seconds nulls last) as detection_place,
        count(detection_seconds) over (partition by source, drill, fresh_node, synthetic) as detections,
        row_number() over (partition by source, drill, fresh_node, synthetic order by recovery_seconds nulls last) as recovery_place,
        count(recovery_seconds) over (partition by source, drill, fresh_node, synthetic) as recoveries
    from {{ ref('fct_drill_runs') }}
    where {{ not_excluded_source() }}
),

summary as (
    select
        source,
        drill,
        fresh_node,
        synthetic,
        max(recovery_from) as recovery_from,
        count(*) as runs,
        count(detection_seconds) as runs_detected,
        count(recovery_seconds) as runs_recovered,
        {{ count_rows('within_limit') }} as runs_within_limit,
        avg(case when abs(2 * detection_place - detections - 1) <= 1 then detection_seconds end) as median_detection_seconds,
        avg(case when abs(2 * recovery_place - recoveries - 1) <= 1 then recovery_seconds end) as median_recovery_seconds
    from runs
    group by source, drill, fresh_node, synthetic
)

select
    *,
    {{ xdb_ratio('runs_within_limit', 'runs') }} as share_within_limit
from summary
