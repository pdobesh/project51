{#
  srv_gate_summary passes the cost of the splits dev and held-out on, and a metric adds them up. That is right only
  when the mart gives each split its own cost: with the total on every row it would count twice. Returns the
  configurations of a suite where the splits do not add up to the row `all`.
#}
select run_label, config_hash, config
from {{ ref('mart_gate_summary') }}
group by run_label, config_hash, config
having abs(
    sum(case when task_split = 'all' then cast(cost_usd as double) else 0 end)
    - sum(case when task_split in ('dev', 'held-out') then cast(cost_usd as double) else 0 end)
) > 0.000001
