{#
  One row per chunk of one version of the knowledge index of Brief 13: the events kb_chunk_indexed (source
  kb_index). No free text: title, heading path and text are not in the event.
  occurred_at is the commit time of the document's pinned commit, not the time of the build.
#}
select
    event_id,
    schema_version,
    occurred_at,
    synthetic,
    {{ payload_columns({
        'index_version': 'int',
        'chunk_id': 'text',
        'doc_id': 'text',
        'doc_type': 'text',
        'trust': 'text',
        'collection': 'text',
        'chunker': 'text',
        'gen_ai_request_model': 'text',
        'dimension': 'int',
        'gen_ai_usage_input_tokens': 'int'
    }) }}
from {{ stg_events() }}
where event_type = 'kb_chunk_indexed'
