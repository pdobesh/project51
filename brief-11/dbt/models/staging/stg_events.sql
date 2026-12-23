{#
  One row per event, whatever number of batches it came in. A loaded event is final (data-interfaces-v1.md, I3): an
  event_id that is already here is left out before the merge, so a second load changes nothing, not even batch_id.
  An event that comes in two new batches is taken from the first one by commit and batch ID; the content is the same,
  which the test raw_event_has_one_content checks.
  A broken line can arrive as a row of nulls, if the SerDe of the raw table skips malformed JSON. It has no event_id
  and is left out; the test raw_row_without_event_id warns with their number.
  Models below never name this table: they call the macro stg_events().
#}
{{ config(
    materialized='incremental',
    incremental_strategy='merge',
    unique_key='event_id',
    on_schema_change='fail',
    partitioned_by=xdb_partitions(['day(occurred_at)']),
    enabled=not var('stg_events_external', false)
) }}

with ranked as (
    select
        *,
        row_number() over (partition by event_id order by source_commit, batch_id) as copy_number
    from ({{ raw_events() }}) as raw
    where event_id is not null
    {% if is_incremental() -%}
    and event_id not in (select event_id from {{ this }})
    {%- endif %}
)

select
    event_id,
    event_type,
    schema_version,
    source,
    dt,
    {{ xdb_utc_timestamp('occurred_at') }} as occurred_at,
    source_repo,
    source_commit,
    source_path,
    synthetic,
    payload,
    content_sha256,
    batch_id
from ranked
where copy_number = 1
