{#
  The raw events as they are stored, with the object path as object_path.
  Athena: the external table over the raw bucket, "$path" is the object. DuckDB: the files below the variable raw_path.
#}
{% macro xdb_raw_events() -%}
  {%- set raw = source('rl_raw', 'events') -%}
  {%- set columns = ['event_id', 'event_type', 'schema_version', 'source', 'dt', 'occurred_at', 'source_repo',
                     'source_commit', 'source_path', 'synthetic', 'content_sha256'] -%}
  {%- if xdb_engine() == 'athena' -%}
    select {{ columns | join(', ') }}, payload, "$path" as object_path
    from {{ raw }}
  {%- else -%}
    select {{ columns | join(', ') }}, cast(payload as varchar) as payload, filename as object_path
    from read_json(
      '{{ var("raw_path") }}/source=*/dt=*/batch=*/events.ndjson',
      format = 'newline_delimited',
      columns = {event_id: 'VARCHAR', event_type: 'VARCHAR', schema_version: 'INTEGER', occurred_at: 'VARCHAR',
                 source_repo: 'VARCHAR', source_commit: 'VARCHAR', source_path: 'VARCHAR', synthetic: 'BOOLEAN',
                 content_sha256: 'VARCHAR', payload: 'JSON'},
      hive_partitioning = true,
      hive_types = {source: VARCHAR, dt: VARCHAR, batch: VARCHAR},
      filename = true
    )
  {%- endif -%}
{%- endmacro %}

{# batch_id from .../batch=<16 hex>/events.ndjson; null when the path has none, which the not_null test finds. #}
{% macro xdb_batch_id(path) -%}
  nullif(regexp_extract({{ path }}, 'batch=([0-9a-f]{16})/', 1), '')
{%- endmacro %}
