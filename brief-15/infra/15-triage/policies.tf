# The five Cedar policies of the target `evidence`, in Brief 14's policy engine rl_data_tools.
#
# Default deny: a call is allowed only when a permit matches it. The templates are the ones
# gateway/policies/render.py renders for the offline matrix; the tests compare Terraform's render with
# gateway/tests/rendered/. The text that is tested offline is the text that is deployed.
#
# Policies and gateway targets take no tags, the one exception to the tagging rule.

locals {
  # Key: the policy name, which also names its template and its golden render. Policy names are unique in the
  # account; the prefix is the target.
  policies = {
    evidence_get_batch_summary  = "rl-data-agent may read the record of one batch."
    evidence_get_check_results  = "rl-data-agent may read the check results of one batch."
    evidence_get_column_stats   = "rl-data-agent may read the statistics of one column."
    evidence_get_recent_batches = "rl-data-agent may list the batches of one source, 1 to 14 days back."
    evidence_get_schema_diff    = "rl-data-agent may compare the fields of one batch with the contract."
  }
}

resource "aws_bedrockagentcore_policy" "evidence" {
  for_each = local.policies

  name             = each.key
  description      = each.value
  policy_engine_id = local.policy_engine_id
  # The service's own default, written down so that it stays: the analyzer refuses a policy that allows
  # everything, allows nothing, or reads an argument the tool does not have.
  validation_mode = "FAIL_ON_ANY_FINDINGS"

  definition {
    cedar {
      statement = templatefile("${local.brief}/gateway/policies/${each.key}.cedar.tftpl", {
        account_id  = local.account_id
        gateway_arn = local.gateway_arn
      })
    }
  }

  # The analyzer checks a policy against the tools of the gateway, so the target has to exist first. When the
  # stack is removed the order turns round: the permits go before the tools.
  depends_on = [module.evidence]
}
