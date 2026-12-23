{#
  What is wrong with the feed, one row per problem; empty when all is well. Nothing reads this model, so
  its failing test turns the run red without stopping dim_drill or the snapshot.

  error: needs a repair. gap, conflicting_content, invalid_record and time_not_later above the applied
         number hold the feed there; a conflict with a change already applied is reported only.
  warn:  the change was applied, but its operation does not fit the state before it.
#}
{{ config(materialized='table') }}

with changes as (
    select * from {{ ref('stg_dim_drill_changes') }}
),

applied as (
    select l.*, lag(l.op) over (partition by l.drill order by l.change_seq) as previous_op
    from {{ ref('stg_dim_drill_change_log') }} l
),

watermark as (
    select coalesce(max(change_seq), 0) as applied_to from applied
),

held as (
    select c.change_seq, min(c.drill) as drill, min(c.changed_at) as changed_at, count(*) as contents
    from changes c
    cross join watermark w
    where c.change_seq > w.applied_to
    group by c.change_seq
),

held_after as (
    select h.change_seq, coalesce(lag(h.change_seq) over (order by h.change_seq), w.applied_to) as previous_seq
    from held h
    cross join watermark w
),

times as (
    select change_seq, drill, changed_at,
           lag(changed_at) over (partition by drill order by change_seq) as previous_changed_at
    from (
        select change_seq, drill, changed_at from applied
        union all
        select change_seq, drill, changed_at from held
    ) a
),

-- delivered again with another content after it was applied
changed_later as (
    select {{ dim_drill_change_columns() }} from changes
    where change_seq between 1 and (select applied_to from watermark)
    except
    select {{ dim_drill_change_columns() }} from applied
),

problems as (
select 'gap' as problem, 'error' as severity,
       previous_seq + 1 as first_change_seq, change_seq - 1 as last_change_seq, cast(null as varchar) as drill
from held_after
where change_seq > previous_seq + 1
union all
select 'conflicting_content', 'error', change_seq, change_seq, drill
from held
where contents > 1
union all
select distinct 'conflicting_content', 'error', change_seq, change_seq, drill
from changed_later
union all
select 'invalid_record', 'error', c.change_seq, c.change_seq, c.drill
from changes c
cross join watermark w
where not c.is_valid and (c.change_seq is null or c.change_seq < 1 or c.change_seq > w.applied_to)
union all
select 'time_not_later', 'error', t.change_seq, t.change_seq, t.drill
from times t
cross join watermark w
where t.change_seq > w.applied_to and t.changed_at <= t.previous_changed_at
union all
select case op
           when 'insert' then 'insert_of_existing_key'
           when 'update' then 'update_of_unknown_key'
           else 'delete_of_unknown_key'
       end,
       'warn', change_seq, change_seq, drill
from applied
where (op = 'insert' and previous_op in ('insert', 'update'))
   or (op in ('update', 'delete') and coalesce(previous_op, 'delete') = 'delete')
)

-- a text literal is varchar(n) on Athena; the table gets plain varchar
select
    cast(problem as varchar) as problem,
    cast(severity as varchar) as severity,
    first_change_seq,
    last_change_seq,
    drill
from problems
