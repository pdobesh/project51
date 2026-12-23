{#
  mart_ingest_lag (Brief 12, PLAN.md D21): per source and landing day, how long batches waited from
  landing to publish and how each one ended. Reads the append-only status log rl_ops.ops_batches
  and takes the last row per batch as its final status (what v_batch_status does on Athena, done
  here so the DuckDB target needs no view). Cross-engine SQL: row_number, date_diff (same signature
  and direction on Trino and DuckDB) and the xdb_percentile macro. The day comes from landed_at: the dt=
  part of the key is the day of the events, which is another day for a late batch.
#}
{{ config(materialized='table') }}

with log as (
    select
        batch_id,
        source,
        cast(cast(cast(landed_at as timestamp) as date) as varchar) as landed_day,
        status,
        cast(landed_at as timestamp) as landed_at,
        cast(published_at as timestamp) as published_at,
        row_number() over (partition by batch_id order by cast(recorded_at as timestamp) desc) as rn
    from {{ source('rl_ops', 'ops_batches') }}
),

final as (
    select batch_id, source, landed_day, status, landed_at, published_at
    from log
    where rn = 1
),

published as (
    select batch_id, date_diff('second', landed_at, published_at) as lag_seconds
    from final
    where status = 'published' and published_at is not null
)

select
    f.source,
    f.landed_day as dt,
    count(*) as batches,
    sum(case when f.status = 'published' then 1 else 0 end) as published,
    sum(case when f.status = 'quarantined' then 1 else 0 end) as quarantined,
    sum(case when f.status = 'duplicate_object' then 1 else 0 end) as duplicate_objects,
    sum(case when f.status = 'error' then 1 else 0 end) as errors,
    sum(case when f.status = 'unpublished' then 1 else 0 end) as unpublished,
    sum(case when f.status in ('received', 'validated', 'audited') then 1 else 0 end) as in_flight,
    {{ xdb_percentile('p.lag_seconds', 0.5) }} as lag_p50_seconds,
    {{ xdb_percentile('p.lag_seconds', 0.95) }} as lag_p95_seconds,
    max(p.lag_seconds) as lag_max_seconds,
    max({{ xdb_timestamp('f.landed_at') }}) as last_landed_at,
    max({{ xdb_timestamp('f.published_at') }}) as last_published_at
from final f
left join published p on p.batch_id = f.batch_id
group by f.source, f.landed_day
