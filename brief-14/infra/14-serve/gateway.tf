# The gateway rl-data-tools with its target `metric`. This stack owns the gateway and its mode, also for
# the target that Brief 15 adds from its own root with module tool-target (PLAN.md, U10).

module "data_gateway" {
  source = "../modules/tool-gateway"

  name             = "rl-data-tools"
  gateway_role_arn = "${local.role_arn_prefix}/rl-data-gateway"
  # The newest version with the initialize handshake (docs/reference-agentcore.md, section 3).
  mcp_version   = "2025-11-25"
  policy_engine = { arn = aws_bedrockagentcore_policy_engine.data_tools.policy_engine_arn, mode = var.policy_mode }
  deliveries    = var.gateway_deliveries
  tags          = local.tags

  targets = merge({
    metric = {
      function_name     = "rl-data-tool-metric"
      function_role_arn = "${local.role_arn_prefix}/rl-data-tool-metric"
      package           = var.metric_package
      handler           = "gateway.functions.metric.handler.lambda_handler"
      tools_json        = file("${local.brief}/gateway/tools.schema.json")
      timeout           = 30
      # For the CPU, not for the memory: Lambda gives a full vCPU at 1769 MB. The import of sqlglot took
      # 3.3 s of CPU time on a laptop without bytecode, and the zip holds none. With the 256 MB of Brief 6
      # a cold start would come close to the 30 s of the timeout.
      memory_size = 1769
      environment = {
        BUDGET_TABLE = aws_dynamodb_table.budget.name
        WORKGROUP    = aws_athena_workgroup.agent.name
      }
    }
    }, var.sql_target_enabled ? {
    # Arm F of the evaluation: free SQL (PLAN.md, section 6). The role, the workgroup and the budget are those of
    # `metric`, as the brief asks: what a query can reach is the same, whoever wrote it.
    sql = {
      function_name     = "rl-data-tool-sql"
      function_role_arn = "${local.role_arn_prefix}/rl-data-tool-metric"
      package           = var.sql_package
      handler           = "gateway.functions.sql.handler.lambda_handler"
      tools_json        = file("${local.brief}/gateway/functions/sql/tools.schema.json")
      # Two executions, the EXPLAIN and the query, each stopped by the function after its own limit.
      timeout     = 60
      memory_size = 1769
      environment = {
        BUDGET_TABLE = aws_dynamodb_table.budget.name
        WORKGROUP    = aws_athena_workgroup.agent.name
      }
    }
  } : {})
}
