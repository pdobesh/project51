{# One row per run of the agent on one case (Briefs 5, 6 and 10). The event type `agent_run`, typed. #}
{{ config(materialized=xdb_typed_view()) }}
select
    {{ envelope_columns() }},
    {{ payload_columns({
        'agent_run_id': 'text',
        'occurred_at_precision': 'text',
        'semconv_version': 'text',
        'gen_ai_operation_name': 'text',
        'gen_ai_provider_name': 'text',
        'gen_ai_request_model': 'text',
        'gen_ai_request_max_tokens': 'int',
        'gen_ai_request_temperature': 'num',
        'gen_ai_request_top_k': 'int',
        'gen_ai_response_finish_reasons': 'list',
        'gen_ai_usage_input_tokens': 'int',
        'gen_ai_usage_output_tokens': 'int',
        'error_type': 'text',
        'agent_mode': 'text',
        'case_id': 'text',
        'alert_name': 'text',
        'trial': 'int',
        'config_hash': 'text',
        'model_calls': 'int',
        'tool_calls': 'int',
        'model_latency_ms': 'int',
        'throttle_retries': 'int',
        'final_root_cause': 'text',
        'final_action_class': 'text',
        'violation': 'text',
        'unknown_tools_requested': 'int',
        'cost_usd': 'money',
        'pricing_publication_date': 'time',
        'first_request_sha256': 'text'
    }) }}
from {{ stg_events() }}
where event_type = 'agent_run'
