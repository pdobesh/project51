{# One row per run of a platform failure drill (Briefs 3 and 4). The event type `drill_run`, typed. #}
{{ config(materialized=xdb_typed_view()) }}
select
    {{ envelope_columns() }},
    {{ payload_columns({
        'run': 'text',
        'drill': 'text',
        'passed': 'bool',
        'detected': 'bool',
        'detection_seconds': 'num',
        'detection_from': 'text',
        'detection_limit_seconds': 'int',
        'detection_within_limit': 'bool',
        'recovery_seconds': 'num',
        'recovery_from': 'text',
        'recovery_limit_seconds': 'int',
        'recovery_within_limit': 'bool',
        'firing_at': 'time',
        'mitigated_at': 'time',
        'mitigated_by': 'text',
        'resolved_at': 'time',
        'held_seconds': 'num',
        'approval_wait_seconds': 'num',
        'health_after_cleanup': 'bool',
        'rpo_seconds': 'num',
        'rpo_limit_seconds': 'int',
        'rows_lost': 'int',
        'rows_late': 'int',
        'checksum_match': 'bool',
        'fresh_node': 'bool',
        'instance_changed': 'bool',
        'rule_present': 'bool',
        'observation_window_seconds': 'int',
        'alerts': 'length'
    }) }}
from {{ stg_events() }}
where event_type = 'drill_run'
