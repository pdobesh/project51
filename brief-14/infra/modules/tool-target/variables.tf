variable "gateway_id" {
  description = "ID of the gateway that gets the target, <name>-<10 characters>. The gateway may belong to another root module."
  type        = string
}

variable "target_name" {
  description = "Target name. MCP and Cedar see each tool as <target>___<tool>."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9]*$", var.target_name))
    error_message = "The target name is lower-case letters and digits only, so <target>___<tool> splits on the first ___ and the service accepts it (no underscore)."
  }
}

variable "function_name" {
  description = "Lambda function name, rl-data-<words>. The gateway's role must be allowed to invoke it."
  type        = string

  validation {
    condition     = can(regex("^rl-data-[a-z]+(-[a-z]+)*$", var.function_name)) && length(var.function_name) <= 64
    error_message = "The function name is rl-data-<lower-case words joined by hyphens>, at most 64 characters: bootstrap grants name functions this way."
  }
}

variable "function_role_arn" {
  description = "Execution role of the function (shared bootstrap, path /rl/data/)."
  type        = string
}

variable "package" {
  description = "Path of the function's zip."
  type        = string
}

variable "handler" {
  description = "Python handler of the function."
  type        = string
}

variable "runtime" {
  description = "Lambda runtime."
  type        = string
  default     = "python3.12"

  validation {
    condition     = can(regex("^python3\\.[0-9]+$", var.runtime))
    error_message = "The runtime is python3.<minor>: the lab's tool functions are Python."
  }
}

variable "architecture" {
  description = "Instruction set of the function. arm64 costs less per GB-second."
  type        = string
  default     = "arm64"

  validation {
    condition     = contains(["arm64", "x86_64"], var.architecture)
    error_message = "architecture is arm64 or x86_64."
  }
}

variable "memory_size" {
  description = "Memory of the function in MB. Lambda gives CPU in proportion to it."
  type        = number
  default     = 256
}

variable "timeout" {
  description = "Timeout of the function in seconds."
  type        = number
  default     = 30
}

variable "environment" {
  description = "Environment variables of the function."
  type        = map(string)
  default     = {}
}

variable "tools" {
  description = "The `tools` of a tools.schema.json file: name, description and inputSchema of each tool."
  type        = any

  # The gateway knows no other keyword (docs/reference-agentcore.md, section 4), and main.tf would drop one
  # in silence. An `enum` in the file would then look like a limit that nobody enforces, so it stops the plan.
  validation {
    condition = alltrue(flatten([
      for tool in var.tools : [
        length(setsubtract(keys(tool), ["name", "description", "inputSchema"])) == 0,
        length(setsubtract(keys(tool.inputSchema), ["type", "properties", "required"])) == 0,
        tool.inputSchema.type == "object",
        [
          for p in values(tool.inputSchema.properties) : [
            length(setsubtract(keys(p), ["type", "description", "items", "properties", "required"])) == 0,
            [for nested in values(try(p.properties, {})) : length(setsubtract(keys(nested), ["type", "description", "items"])) == 0],
          ]
        ],
      ]
    ]))
    error_message = "A tool has a keyword the gateway's tool schema does not know: use type, description, properties, required and items only."
  }

  validation {
    condition = alltrue(flatten([
      for tool in var.tools : [
        for p in values(tool.inputSchema.properties) : [
          contains(["string", "number", "integer", "boolean", "array", "object"], p.type),
          p.type != "array" || try(contains(["string", "number", "integer", "boolean"], p.items.type), false),
          p.type != "object" || try(length(p.properties) > 0, false),
          # Deeper levels need items_json with nested schemas or properties_json. No tool of the lab has them, so
          # nobody has seen how the service answers; refuse them until one does.
          [
            for nested in values(try(p.properties, {})) : (
              contains(["string", "number", "integer", "boolean"], nested.type)
              || (nested.type == "array" && try(contains(["string", "number", "integer", "boolean"], nested.items.type), false))
            )
          ],
        ]
      ]
    ]))
    error_message = "An argument is a scalar, an array of scalars, or an object whose keys are scalars or arrays of scalars."
  }

  validation {
    condition = alltrue(flatten([
      for tool in var.tools : [
        [for name in tool.inputSchema.required : contains(keys(tool.inputSchema.properties), name)],
        [for p in values(tool.inputSchema.properties) : [for name in try(p.required, []) : contains(keys(try(p.properties, {})), name)]],
      ]
    ]))
    error_message = "A tool requires an argument that it does not declare."
  }
}

variable "log_retention_days" {
  description = "Retention of the function's log group."
  type        = number
  default     = 7
}

variable "tags" {
  description = "Tags of the function and its log group. The gateway target takes none."
  type        = map(string)
}
