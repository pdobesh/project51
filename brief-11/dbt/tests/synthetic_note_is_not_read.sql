{#
  synthetic_note is the one event type with free text, and the text is untrusted. No model below stg_events may read
  it (data-interfaces-v1.md, I18). Each staging model selects its own type; this checks the result.
#}
select notes.event_id
from {{ stg_events() }} as notes
where notes.event_type = 'synthetic_note'
  and notes.event_id in (
    select event_id from {{ ref('stg_drill_runs') }}
    union all select event_id from {{ ref('stg_eval_results') }}
    union all select event_id from {{ ref('stg_agent_runs') }}
    union all select event_id from {{ ref('stg_tool_calls') }}
    union all select event_id from {{ ref('stg_data_drill_runs') }}
  )
