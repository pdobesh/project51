{#
  One row per configuration hash and configuration A to D (project50: evals/configs.py). The settings come from the
  newest trial, a real one before a generated one.
#}
with trials as (
    select
        *,
        max(gen_ai_request_model) over (partition by config_hash, config, synthetic) as model_of_config,
        row_number() over (
            partition by config_hash, config
            order by case when synthetic then 1 else 0 end, occurred_at desc, event_id
        ) as place
    from {{ ref('fct_eval_results') }}
    where {{ not_excluded_source() }}
)

select
    config_hash,
    config,
    'cfg-' || substr(config_hash, 1, 12) as config_short,
    case config
        when 'A' then 'rules'
        when 'B' then 'agent-with-tools'
        when 'C' then 'agent-single-shot'
        when 'D' then 'rules-then-agent'
    end as config_kind,
    rules_hash,
    -- null for A, where no model runs; for D the model of the trials routed to the agent
    model_of_config as gen_ai_request_model,
    tools_backend,
    trials_per_task,
    pricing_publication_date,
    synthetic
from trials
where place = 1
