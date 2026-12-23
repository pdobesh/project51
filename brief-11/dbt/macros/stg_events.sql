{#
  Where the models under stg_events read from (Brief 11 PLAN.md R1, Brief 12 PLAN.md D4).

  Default: the dbt model stg_events (ref), on every target. With the variable stg_events_external
  set to true, the Iceberg table rl_stg.stg_events that Brief 12's pipeline publishes into (source).
  The stg_events model carries `enabled = not var('stg_events_external', false)`, so with the
  switch on dbt never writes into the table it does not own. Brief 12 flips the switch in the
  Athena deploy invocation once its pipeline is the only writer.
#}
{% macro stg_events() -%}
  {%- if var('stg_events_external', false) -%}
    {{ return(source('rl_stg', 'stg_events')) }}
  {%- else -%}
    {{ return(ref('stg_events')) }}
  {%- endif -%}
{%- endmacro %}
