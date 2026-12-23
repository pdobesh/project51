# The shared bootstrap of Brief 11 creates every role from bootstrap/roles.yaml. This stack only looks them
# up. The fifth role, rl-data-operator, belongs to the owner and is given to no service.
data "aws_iam_role" "runtime" {
  for_each = toset(["rl-data-fn-validate", "rl-data-fn-diagnose", "rl-data-sfn-ingest", "rl-data-events-ingest"])

  name = each.key

  lifecycle {
    postcondition {
      condition     = self.path == "/rl/data/"
      error_message = "The role ${each.key} is not under /rl/data/, so it is not the one the bootstrap creates."
    }
  }
}
