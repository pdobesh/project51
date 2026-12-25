# Handover of Brief 13: the target `kb` of rl-data-tools. Its function already exists (stack 13-kb of Brief 13),
# so the module tool-target, which creates a function, does not fit. The tool is described in
# gateway/kb/tools.schema.json; the blocks below say the same.
resource "aws_bedrockagentcore_gateway_target" "kb" {
  name               = "kb"
  description        = "Function rl-data-fn-kb-search: kb_search."
  gateway_identifier = module.data_gateway.gateway_id

  credential_provider_configuration {
    gateway_iam_role {}
  }

  target_configuration {
    mcp {
      lambda {
        lambda_arn = "arn:${local.partition}:lambda:eu-north-1:${local.account_id}:function:rl-data-fn-kb-search"

        tool_schema {
          inline_payload {
            name        = local.kb_tool.name
            description = local.kb_tool.description

            input_schema {
              type = "object"

              property {
                name        = "query"
                type        = "string"
                description = local.kb_tool.inputSchema.properties.query.description
                required    = true
              }
              property {
                name        = "k"
                type        = "integer"
                description = local.kb_tool.inputSchema.properties.k.description
              }
              property {
                name        = "doc_type"
                type        = "string"
                description = local.kb_tool.inputSchema.properties.doc_type.description
              }
            }
          }
        }
      }
    }
  }
}

locals {
  kb_tool = jsondecode(file("${local.brief}/gateway/kb/tools.schema.json")).tools[0]
}
