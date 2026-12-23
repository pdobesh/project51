{#
  The changes that were applied, in the order of change_seq, without a hole: 1, 2, ... n.

  A run takes the delivered changes above n and applies them up to the first one it must not pass:
  a missing number, two contents for one number, an invalid record, or a time that is not later than
  the previous change of the same drill. What comes after waits for a later run. So the tables below
  always show a state that the source really had, and a row here never changes.

  full_refresh = false: a rebuild from the feed could stop earlier than the log already is.
#}
{{ config(
    materialized='incremental',
    incremental_strategy='merge',
    unique_key='change_seq',
    on_schema_change='fail',
    full_refresh=false
) }}

with applied as (
    {%- if is_incremental() %}
    select change_seq, drill, changed_at from {{ this }}
    {%- else %}
    select change_seq, drill, changed_at from {{ ref('stg_dim_drill_changes') }} where false
    {%- endif %}
),

watermark as (
    select coalesce(max(change_seq), 0) as applied_to from applied
),

delivered as (
    select
        c.*,
        count(*) over (partition by c.change_seq) as contents,
        row_number() over (partition by c.change_seq order by c.batch_id) as pick
    from {{ ref('stg_dim_drill_changes') }} c
    cross join watermark w
    where c.change_seq > w.applied_to
),

-- one row per new number, next to the number expected at its place
numbered as (
    select d.*, w.applied_to + row_number() over (order by d.change_seq) as expected_seq
    from delivered d
    cross join watermark w
    where d.pick = 1
),

times as (
    select change_seq, lag(changed_at) over (partition by drill order by change_seq) as previous_changed_at
    from (
        select change_seq, drill, changed_at from applied
        union all
        select change_seq, drill, changed_at from numbered
    ) a
),

first_held as (
    select min(n.change_seq) as change_seq
    from numbered n
    join times t on t.change_seq = n.change_seq
    where n.change_seq <> n.expected_seq
       or n.contents > 1
       or not n.is_valid
       or n.changed_at <= t.previous_changed_at
)

select
    n.change_seq,
    n.op,
    n.changed_at,
    n.drill,
    n.source_repo,
    n.detection_from,
    n.detection_limit_seconds,
    n.recovery_from,
    n.recovery_limit_seconds,
    n.synthetic,
    n.batch_id
from numbered n
cross join first_held h
where h.change_seq is null or n.change_seq < h.change_seq
