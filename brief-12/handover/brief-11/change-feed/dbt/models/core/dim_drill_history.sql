{#
  The versions the snapshot saw, without the markers of deleted drills. A deleted drill has only
  closed rows. A version that came and went between two runs is not here (README, "What the snapshot
  cannot show").
#}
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
    dbt_valid_from as valid_from,
    dbt_valid_to as valid_to
from {{ ref('snap_dim_drill') }}
where not is_deleted
