{# One row per tool the model asked for in an agent run. The event type `tool_call`, typed. #}
select
    {{ envelope_columns() }},
    {{ payload_columns({
        'agent_run_id': 'text',
        'occurred_at_precision': 'text',
        'semconv_version': 'text',
        'step': 'int',
        'call_index': 'int',
        'gen_ai_operation_name': 'text',
        'gen_ai_tool_name': 'text',
        'gen_ai_tool_call_id': 'text',
        'status': 'text',
        'error_type': 'text',
        'duration_ms': 'int',
        'arguments_sha256': 'text',
        'evidence_sha256': 'text'
    }) }}
from {{ stg_events() }}
where event_type = 'tool_call'
