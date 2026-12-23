{# The macro of Brief 12 (brief-12/handover/brief-11/dbt/macros/stg_events.sql), shortened. #}
{% macro stg_events() -%}
  {%- if var('stg_events_external', false) -%}{{ return(source('rl_stg', 'stg_events')) }}{%- else -%}{{ return(ref('stg_events')) }}{%- endif -%}
{%- endmacro %}
