{#
  The delivered changes with types, one row per different content: a change that was delivered twice
  is one row here. Two rows with one change_seq mean two contents for one number, which is an error.
  Batches in the variable change_feed_ignored_batches are left out (README, "Repair").
#}
{{ config(materialized='ephemeral') }}

with typed as (
    select
        change_seq,
        op,
        {{ xdb_utc_timestamp('changed_at') }} as changed_at,
        drill,
        source_repo,
        detection_from,
        detection_limit_seconds,
        recovery_from,
        recovery_limit_seconds,
        synthetic,
        batch_id
    from {{ source('change_feed', 'dim_drill_changes') }}
    {%- set ignored = var('change_feed_ignored_batches', []) %}
    {%- if ignored %}
    where coalesce(batch_id, '') not in ('{{ ignored | join("', '") }}')
    {%- endif %}
)

select
    {{ dim_drill_change_columns() }},
    min(batch_id) as batch_id,
    coalesce(
        change_seq >= 1
        and changed_at is not null
        and drill is not null
        and synthetic is not null
        and (
            op = 'delete'
            or (op in ('insert', 'update')
                and source_repo is not null and recovery_from is not null and recovery_limit_seconds is not null)
        ),
        false
    ) as is_valid
from typed
group by {{ dim_drill_change_columns() }}
