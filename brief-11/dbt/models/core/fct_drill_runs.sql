{# One row per run of a platform failure drill, failed runs and synthetic ones included. #}
select
    *,
    -- a drill without a detection limit (restore-db) is judged by its recovery alone
    recovery_within_limit and coalesce(detection_within_limit, true) as within_limit
from {{ ref('stg_drill_runs') }}
