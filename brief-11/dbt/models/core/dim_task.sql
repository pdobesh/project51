{#
  One row per task: every number of the case map and every task of an evaluation. Split and kind can change when
  tasks are relabelled, so they come from the newest trial, a real one before a generated one.
#}
with newest as (
    select
        task_id, task_split, task_kind, synthetic,
        row_number() over (
            partition by task_id
            order by case when synthetic then 1 else 0 end, occurred_at desc, event_id
        ) as place
    from {{ ref('fct_eval_results') }}
    where {{ not_excluded_source() }}
)

select
    coalesce(cases.task_id, evaluated.task_id) as task_id,
    cases.case_name,
    cases.alert_name,
    evaluated.task_split,
    evaluated.task_kind,
    -- null: the task was never evaluated, so split and kind are not known here
    evaluated.synthetic as labels_are_synthetic
from {{ ref('case_map') }} as cases
full outer join (select * from newest where place = 1) as evaluated on evaluated.task_id = cases.task_id
