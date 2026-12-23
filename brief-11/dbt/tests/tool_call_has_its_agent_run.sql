{# Real tool calls only: the volume generator writes calls without their runs. #}
select calls.event_id
from {{ ref('fct_tool_calls') }} as calls
left join {{ ref('fct_agent_runs') }} as runs on runs.agent_run_id = calls.agent_run_id
where runs.agent_run_id is null and not calls.synthetic
