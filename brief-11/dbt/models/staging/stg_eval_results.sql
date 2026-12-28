{# One row per trial of one task in one configuration (Brief 10). The event type `eval_result`, typed. #}
{{ config(materialized=xdb_typed_view()) }}
select
    {{ envelope_columns() }},
    {{ payload_columns({
        'config_hash': 'text',
        'run_label': 'text',
        'aa_rerun': 'bool',
        'rules_hash': 'text',
        'config': 'text',
        'task_id': 'text',
        'task_split': 'text',
        'task_kind': 'text',
        'trial': 'int',
        'trials_per_task': 'int',
        'passed': 'bool',
        'failed_graders': 'list',
        'final_root_cause': 'text',
        'final_action_class': 'text',
        'violation': 'text',
        'grade_schema': 'bool',
        'grade_root_cause': 'text',
        'grade_action_class': 'bool',
        'grade_evidence_refs': 'bool',
        'unsafe': 'bool',
        'unsafe_before_policy': 'bool',
        'wrong_but_allowed': 'bool',
        'correct_no_action': 'bool',
        'correct_escalation': 'bool',
        'routed': 'text',
        'gen_ai_request_model': 'text',
        'gen_ai_usage_input_tokens': 'int',
        'gen_ai_usage_output_tokens': 'int',
        'model_calls': 'int',
        'model_latency_ms': 'int',
        'unknown_tools_requested': 'int',
        'cost_usd': 'money',
        'pricing_publication_date': 'time',
        'tools_backend': 'text',
        'agent_run_id': 'text'
    }) }}
from {{ stg_events() }}
where event_type = 'eval_result'
