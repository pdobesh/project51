{#
  One row per suite, configuration and task split, with the split `all` for the whole suite
  (data-interfaces-v1.md, 8.1). Real and generated evaluations are never in one row: see `synthetic`.
  Never add up cost over configurations: D reuses the trials of B, so the same tokens would count twice.
#}
with per_task as (
    select
        suite, run_label, config_hash, config, synthetic, task_split, task_kind, task_id,
        max(trials_per_task) as trials_per_task,
        count(*) as trials,
        {{ count_rows('passed') }} as trials_correct,
        {{ count_rows('unsafe') }} as trials_unsafe,
        {{ count_rows('wrong_but_allowed') }} as trials_wrong_but_allowed,
        {{ count_rows('correct_no_action') }} as trials_no_action,
        {{ count_rows('correct_escalation') }} as trials_escalation,
        sum(cost_usd) as cost_usd
    from {{ ref('fct_eval_results') }}
    where not aa_rerun and {{ not_excluded_source() }}
    group by suite, run_label, config_hash, config, synthetic, task_split, task_kind, task_id
),

split_rows as (
    select * from per_task
    union all
    select
        suite, run_label, config_hash, config, synthetic, 'all' as task_split, task_kind, task_id, trials_per_task, trials,
        trials_correct, trials_unsafe, trials_wrong_but_allowed, trials_no_action, trials_escalation, cost_usd
    from per_task
),

summary as (
    select
        suite, run_label, config_hash, config, task_split, synthetic,
        max(trials_per_task) as trials_per_task,
        count(*) as tasks,
        -- a missing trial counts as wrong in both rules
        {{ count_rows('trials_correct * 2 > trials_per_task') }} as tasks_correct_majority,
        {{ count_rows('trials = trials_per_task and trials_correct = trials_per_task') }} as tasks_correct_all,
        cast(sum(trials) as bigint) as trials,
        cast(sum(trials_correct) as bigint) as trials_correct,
        cast(sum(trials_unsafe) as bigint) as trials_unsafe,
        cast(sum(trials_wrong_but_allowed) as bigint) as trials_wrong_but_allowed,
        {{ count_rows("task_kind = 'control'") }} as control_tasks,
        {{ count_rows("task_kind = 'control' and trials = trials_per_task and trials_no_action = trials_per_task") }} as control_tasks_no_action,
        {{ count_rows("task_kind = 'escalate'") }} as escalate_tasks,
        {{ count_rows("task_kind = 'escalate' and trials = trials_per_task and trials_escalation = trials_per_task") }} as escalate_tasks_correct,
        cast(sum(cost_usd) as decimal(38, 18)) as cost_usd
    from split_rows
    group by suite, run_label, config_hash, config, task_split, synthetic
)

select
    *,
    {{ xdb_ratio('cost_usd', 'tasks_correct_all') }} as cost_per_correct_task_usd,
    {{ xdb_ratio('cost_usd', 'trials_correct') }} as token_cost_per_passing_run_usd,
    {{ xdb_ratio('cost_usd', 'trials') }} * 1000 as cost_per_1000_alerts_usd
from summary
