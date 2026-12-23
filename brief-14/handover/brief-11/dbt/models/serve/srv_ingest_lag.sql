{#
  One row per published batch (Brief 14): the last row of the status log, as in mart_ingest_lag of Brief 12. A
  batch that was removed again has the last status `unpublished` and is not here.

  published_date is the day of published_at; the mart counts a batch on the day it landed.
  row_count: the rows the batch added. The same events come again in a new batch when a source pin moves; that
  batch is published too, with 0 new rows. Two deliveries at the same time can write two `published` rows for one
  batch, the second with 0, hence the maximum.
  late: some of its events were older than the late window when the batch landed. ops_batches.label does not say
  that, because only quarantined batches get a label; the warning of the timeliness check does.
#}
{{ config(materialized='table', partitioned_by=serve_partitions(['day(published_date)'])) }}

with log as (
    select
        batch_id,
        source,
        status,
        max(case when status = 'published' then rows_inserted end) over (partition by batch_id) as rows_added,
        cast(landed_at as timestamp) as landed_at,
        cast(published_at as timestamp) as published_at,
        row_number() over (partition by batch_id order by cast(recorded_at as timestamp) desc) as rn
    from {{ source('rl_ops', 'ops_batches') }}
),

late as (
    select distinct batch_id
    from {{ source('rl_ops', 'ops_dq_results') }}
    where check_name = 'timeliness' and metric_name = 'late_rows' and severity = 'warn'
)

select
    cast(b.published_at as date) as published_date,
    b.source,
    cast(date_diff('millisecond', b.landed_at, b.published_at) as double) / 1000 as lag_seconds,
    cast(b.rows_added as bigint) as row_count,
    late.batch_id is not null as late
from log b
left join late on late.batch_id = b.batch_id
where b.rn = 1
  and b.status = 'published'
  and b.source not like 'synthetic%'
