# The policy engine and its Cedar policies (PLAN.md, A8): three, and a fourth while the target `sql` is on.
#
# Default deny: a call is allowed only when a permit matches it. The templates are the ones
# gateway/policies/render.py renders for the offline matrix, and the lists come from the same semantic
# file; the tests compare both renders with gateway/tests/rendered/. The text that is tested offline is
# the text that is deployed.
#
# Policies take no tags, the one exception to the tagging rule, with gateway targets.

locals {
  # Key: the policy name, which also names its template and its golden render.
  policies = merge({
    metric_describe_dataset   = "rl-data-agent and rl-data-eval may read the description of the data product."
    metric_query_metric_agent = "rl-data-agent may read the public metrics, by known dimensions, at most max_rows rows."
    metric_query_metric_eval  = "rl-data-eval may read every metric, by known dimensions, at most max_rows rows."
    }, var.sql_target_enabled ? {
    sql_run_sql_eval = "rl-data-eval, and nobody else, may run free SQL (arm F of the evaluation)."
  } : {})

  # The inside of a Cedar set. Names are lower-case letters, digits and underscores (semantic.schema.json),
  # so they need no escaping.
  cedar_sets = {
    for key, names in {
      public_metrics = [for name, metric in local.semantic.metrics : name if metric.visibility == "public"]
      all_metrics    = keys(local.semantic.metrics)
      dimensions     = keys(local.semantic.dimensions)
    } : key => join(", ", formatlist("\"%s\"", sort(names)))
  }

  policy_statements = {
    for name, _ in local.policies : name => templatefile("${local.brief}/gateway/policies/${name}.cedar.tftpl", merge(local.cedar_sets, {
      account_id  = local.account_id
      gateway_arn = module.data_gateway.gateway_arn
      max_rows    = local.semantic.limits.max_rows
    }))
  }
}

resource "aws_bedrockagentcore_policy_engine" "data_tools" {
  name        = "rl_data_tools"
  description = "Cedar policies of the data gateway rl-data-tools (project51, Brief 14)."
  tags        = local.tags
}

resource "aws_bedrockagentcore_policy" "data_tools" {
  for_each = local.policies

  name             = each.key
  description      = each.value
  policy_engine_id = aws_bedrockagentcore_policy_engine.data_tools.policy_engine_id
  # The service's own default, written down so that it stays: the analyzer refuses a policy that allows
  # everything, allows nothing, or reads an argument the tool does not have.
  validation_mode = "FAIL_ON_ANY_FINDINGS"

  definition {
    cedar {
      statement = local.policy_statements[each.key]
    }
  }

  # The analyzer checks a policy against the tools of the gateway, so the target has to exist first.
  depends_on = [module.data_gateway]
}
