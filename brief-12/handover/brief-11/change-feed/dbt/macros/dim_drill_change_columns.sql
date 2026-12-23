{# The content of one change, everything except the batch that carried it. Two deliveries of a
   sequence number are the same change when all of these are equal. #}
{% macro dim_drill_change_columns() -%}
change_seq, op, changed_at, drill, source_repo, detection_from, detection_limit_seconds, recovery_from, recovery_limit_seconds, synthetic
{%- endmacro %}
