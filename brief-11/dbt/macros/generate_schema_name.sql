{#
  Models go to the database named in dbt_project.yml, exactly as written. With scratch_schema everything goes there:
  a pull request may write only databases named rl_pr_*. The name is also a path (see profiles.yml), so it is checked.
#}
{% macro generate_schema_name(custom_schema_name, node) -%}
  {%- set scratch = var('scratch_schema', '') -%}
  {%- if scratch -%}
    {%- if not modules.re.match('^rl_pr_[0-9]+(_[a-z0-9]+)?$', scratch) -%}
      {{ exceptions.raise_compiler_error("scratch_schema must look like rl_pr_12 or rl_pr_12_parity") }}
    {%- endif -%}
    {{ scratch }}
  {%- else -%}
    {{ custom_schema_name or target.schema }}
  {%- endif -%}
{%- endmacro %}
