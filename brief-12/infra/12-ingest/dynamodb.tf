# The lock on rl_stg.stg_events: one item while a batch is being published or removed (PLAN.md D6).
#
# No TTL. A waiting execution clears a lock by asking whether its holder still runs; an expiry by the clock
# alone could take the lock from a long but healthy run. The state machines read expires_at themselves.
#
# Nothing here outlives an execution, so there is no backup and a destroy may remove the table.
resource "aws_dynamodb_table" "locks" {
  name         = "rl-data-locks"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"

  attribute {
    name = "pk"
    type = "S"
  }
}
