{#
  The last applied change of every drill, deleted ones included. An insert or update carries the whole
  row, so the last change is the state. The snapshot reads this and not dim_drill: it then closes a
  deleted row at the time of the delete, not at the time of the run.
#}
{{ config(materialized='ephemeral') }}

with ranked as (
    select l.*, row_number() over (partition by l.drill order by l.change_seq desc) as newest
    from {{ ref('stg_dim_drill_change_log') }} l
)

select
    drill,
    source_repo,
    detection_from,
    detection_limit_seconds,
    recovery_from,
    recovery_limit_seconds,
    synthetic,
    op = 'delete' as is_deleted,
    change_seq,
    changed_at
from ranked
where newest = 1
