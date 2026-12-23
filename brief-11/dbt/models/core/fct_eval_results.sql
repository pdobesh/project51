{# One row per trial. The A/A reruns are here and only here: no mart counts them. #}
select
    *,
    run_label || '/cfg-' || substr(config_hash, 1, 12) as suite
from {{ ref('stg_eval_results') }}
