{#
  The raw events without replaced batches, within the optional window of days, with batch_id from the object path.
  Read by stg_events and by the test that compares the content of repeated events; nothing else reads the raw data.
#}
{% macro raw_events() -%}
  {%- set replaced = var('replaced_batches', []) -%}
  {%- for batch in replaced if not modules.re.match('^[0-9a-f]{16}$', batch | string) -%}
    {{ exceptions.raise_compiler_error("replaced_batches: not a batch ID: " ~ batch) }}
  {%- endfor -%}
  {%- set days = [] -%}
  {%- for name, sign in [('raw_dt_from', '>='), ('raw_dt_to', '<=')] if var(name, '') -%}
    {%- if not modules.re.match('^[0-9]{4}-[0-9]{2}-[0-9]{2}$', var(name) | string) -%}
      {{ exceptions.raise_compiler_error(name ~ " must be YYYY-MM-DD") }}
    {%- endif -%}
    {%- do days.append("dt " ~ sign ~ " '" ~ var(name) ~ "'") -%}
  {%- endfor -%}
  select *
  from (
    select raw.*, {{ xdb_batch_id('object_path') }} as batch_id
    from ({{ xdb_raw_events() }}) as raw
  ) as batches
  where true
  {%- for day in days %} and {{ day }}{% endfor %}
  {%- if replaced %} and batch_id not in ('{{ replaced | join("', '") }}'){% endif %}
{%- endmacro %}
