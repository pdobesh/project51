{#
  One row per run of a data drill of Brief 12: the events data_drill_run (source data_drill_results).
  Only the fields the serving layer needs. The run is real even though its batch is generated, so the events
  carry synthetic = false. The column is passed on and tested instead of filtered here: with a null in it a
  filter would drop the run without a word. The payload names the fault class: nothing that judges a drill
  batch may read this.
#}
select
    event_id,
    schema_version,
    occurred_at,
    synthetic,
    {{ xdb_json_text('payload', 'drill_class') }} as drill_class,
    {{ xdb_json_text('payload', 'final_status') }} as final_status,
    cast({{ xdb_json_text('payload', 'stage_as_expected') }} as boolean) as stage_as_expected,
    cast({{ xdb_json_text('payload', 'detection_seconds') }} as double) as detection_seconds,
    -- through double, because Athena may give a whole number as 20.0 and refuses that text as a bigint
    cast(cast({{ xdb_json_text('payload', 'bad_rows_published') }} as double) as bigint) as bad_rows_published,
    cast({{ xdb_json_text('payload', 'label_correct') }} as boolean) as label_correct
from {{ stg_events() }}
where event_type = 'data_drill_run'
