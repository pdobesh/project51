{#
  One row per evaluation, configuration and split (Brief 14). The mart has no date, so the day comes from the
  trials, which all carry the time of their results file. Left out: the rows of the split `all`, because a sum
  would count them twice, and the name of the suite, because it holds a configuration hash.
#}
{{ config(materialized='table', partitioned_by=serve_partitions(['day(eval_date)'])) }}

with evaluated as (
    select run_label, config_hash, max(occurred_at) as evaluated_at
    from {{ ref('fct_eval_results') }}
    where not aa_rerun and not synthetic
    group by run_label, config_hash
)

select
    cast(e.evaluated_at as date) as eval_date,
    s.config,
    s.task_split as split,
    cast(s.tasks as bigint) as tasks,
    cast(s.tasks_correct_majority as bigint) as correct_majority,
    cast(s.tasks_correct_all as bigint) as correct_all,
    cast(s.cost_usd as double) as cost_usd
from {{ ref('mart_gate_summary') }} s
left join evaluated e on e.run_label = s.run_label and e.config_hash = s.config_hash
where s.task_split in ('dev', 'held-out')
  and not s.synthetic
