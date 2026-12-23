{#
  One row for each raw line that stg_events leaves out because it has no event_id: a broken line, read as nulls.
  Only a warning, so that one bad line does not stop the build, but it is counted and its batch is named.
#}
{{ config(severity='warn') }}

select source, dt, batch_id
from ({{ raw_events() }}) as raw
where event_id is null
