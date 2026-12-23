{#
  Typed columns from the JSON text in `payload`. `fields` maps a field name to its kind:
    text, bool, num (double), int, money (exact decimal), time (UTC timestamp),
    list (names from a closed list, joined with commas), length (number of elements, column <field>_count)
#}
{% macro payload_columns(fields) -%}
  {%- for name, kind in fields.items() -%}
    {%- set text = xdb_json_text('payload', name) -%}
    {%- if kind == 'text' -%}{{ text }} as {{ name }}
    {%- elif kind == 'bool' -%}cast({{ text }} as boolean) as {{ name }}
    {%- elif kind == 'num' -%}cast({{ text }} as double) as {{ name }}
    {#- through double: Athena may give a whole number as 20.0 and refuses that text as a bigint -#}
    {%- elif kind == 'int' -%}cast(cast({{ text }} as double) as bigint) as {{ name }}
    {%- elif kind == 'money' -%}cast({{ text }} as decimal(38, 18)) as {{ name }}
    {%- elif kind == 'time' -%}{{ xdb_utc_timestamp(text) }} as {{ name }}
    {%- elif kind == 'list' -%}{{ xdb_json_list('payload', name) }} as {{ name }}
    {%- elif kind == 'length' -%}{{ xdb_json_length('payload', name) }} as {{ name }}_count
    {%- else -%}{{ exceptions.raise_compiler_error("payload_columns: unknown kind " ~ kind ~ " of " ~ name) }}
    {%- endif -%}
    {%- if not loop.last %},
    {% endif -%}
  {%- endfor -%}
{%- endmacro %}

{# The envelope, the same in every staging model. #}
{% macro envelope_columns() -%}
    event_id,
    schema_version,
    occurred_at,
    source,
    source_repo,
    source_commit,
    source_path,
    batch_id,
    content_sha256,
    synthetic
{%- endmacro %}
