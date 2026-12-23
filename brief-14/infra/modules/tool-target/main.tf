# One Lambda target of a tool gateway: the function, its log group and the target with the tool schema.
#
# Its own module, and not a part of tool-gateway, because a target may come from another root than its
# gateway: Brief 15 adds the target `evidence` to rl-data-tools from its own stack, with the gateway's ID
# as input. tool-gateway uses this module for the targets of its own root.
#
# Not set on purpose:
#   vpc_config         the functions call AWS APIs over public endpoints; no VPC, no NAT.
#   lambda permission  the gateway calls the function with its own role (gateway_iam_role), so the
#                      function needs no resource policy.

# Created here and not by Lambda, so that it has a retention and goes away with the stack.
resource "aws_cloudwatch_log_group" "function" {
  name              = "/aws/lambda/${var.function_name}"
  retention_in_days = var.log_retention_days
  tags              = var.tags
}

resource "aws_lambda_function" "this" {
  function_name    = var.function_name
  description      = "Tool function of the gateway target ${var.target_name} (project51)."
  role             = var.function_role_arn
  handler          = var.handler
  runtime          = var.runtime
  architectures    = [var.architecture]
  memory_size      = var.memory_size
  timeout          = var.timeout
  filename         = var.package
  source_code_hash = filebase64sha256(var.package)
  publish          = false

  environment {
    variables = var.environment
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.function.name
  }

  tags = var.tags
}

# The tool schema is written from tools.schema.json as it is. Three things differ in form only:
#   - `required` is a list in the file and a flag per property here;
#   - the provider has an `items` block on the first level only, so an array inside an object property
#     gives its items as JSON (docs/reference-agentcore.md, section 4);
#   - the file's order of properties is lost, because the provider keeps them as a set.
resource "aws_bedrockagentcore_gateway_target" "this" {
  name               = var.target_name
  description        = "Function ${var.function_name}: ${join(", ", [for tool in var.tools : tool.name])}."
  gateway_identifier = var.gateway_id

  credential_provider_configuration {
    gateway_iam_role {}
  }

  target_configuration {
    mcp {
      lambda {
        lambda_arn = aws_lambda_function.this.arn

        tool_schema {
          dynamic "inline_payload" {
            for_each = var.tools
            iterator = tool
            content {
              name        = tool.value.name
              description = tool.value.description

              input_schema {
                type = tool.value.inputSchema.type

                dynamic "property" {
                  for_each = tool.value.inputSchema.properties
                  iterator = argument
                  content {
                    name        = argument.key
                    type        = argument.value.type
                    description = argument.value.description
                    required    = contains(tool.value.inputSchema.required, argument.key)

                    dynamic "items" {
                      for_each = argument.value.type == "array" ? [argument.value.items] : []
                      content {
                        type        = items.value.type
                        description = try(items.value.description, null)
                      }
                    }

                    dynamic "property" {
                      for_each = try(argument.value.properties, {})
                      iterator = nested
                      content {
                        name        = nested.key
                        type        = nested.value.type
                        description = nested.value.description
                        required    = contains(try(argument.value.required, []), nested.key)
                        items_json  = nested.value.type == "array" ? jsonencode(nested.value.items) : null
                      }
                    }
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
