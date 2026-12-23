{# Current state: the drills that exist now, with their limits. #}
{{ config(materialized='table') }}

select
    drill,
    source_repo,
    detection_from,
    detection_limit_seconds,
    recovery_from,
    recovery_limit_seconds,
    synthetic,
    change_seq,
    changed_at
from {{ ref('stg_dim_drill_latest') }}
where not is_deleted
