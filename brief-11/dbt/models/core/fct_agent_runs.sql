{# One row per agent run. Brief 5 names a case backup-01, later briefs c001; task_id is the number for both. #}
select
    runs.*,
    coalesce(cases.task_id, runs.case_id) as task_id
from {{ ref('stg_agent_runs') }} as runs
left join {{ ref('case_map') }} as cases on cases.case_name = runs.case_id
